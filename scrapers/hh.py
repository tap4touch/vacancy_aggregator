import os
import time
import html
import re
from typing import Optional, Dict, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import psycopg
from psycopg.rows import dict_row
from db.pool import pool
from dotenv import load_dotenv, find_dotenv
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from utils.geoapify_quota import require, count, GeoapifyLimitReached

load_dotenv(find_dotenv())
DB_DSN = os.getenv("DB_DSN")
HH_UA  = os.getenv("HH_USER_AGENT") or "VacancyAgg/1.0 (tg)"

MSK = ZoneInfo("Europe/Moscow")

def _build_session(user_agent: str) -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": user_agent,
        "HH-User-Agent": user_agent,
        "Accept": "application/json",
    })
    retry = Retry(
        total=5, connect=5, read=5, status=5,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=frozenset(["GET"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=20, pool_maxsize=50)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s

SESSION = _build_session(HH_UA)
GEO_SESSION = _build_session(HH_UA)

TAG_RE = re.compile(r"<[^>]+>")
WS_RE  = re.compile(r"\s+")

def strip_html(s: str) -> str:
    s = html.unescape(s or "")
    s = TAG_RE.sub(" ", s)
    s = WS_RE.sub(" ", s).strip()
    return s

def map_currency(cur: Optional[str]) -> Optional[str]:
    if not cur:
        return None
    return "RUB" if cur == "RUR" else cur.upper()

def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")

SCHEDULE_ID_TO_RU = {
    "fullDay": "Полный день",
    "shift": "Сменный график",
    "flexible": "Гибкий график",
    "flyInFlyOut": "Вахтовый метод",
    "remote": "Удалённая работа",
    "partTime": "Частичная занятость",
}

def map_schedule(schedule_obj: dict | None) -> Tuple[Optional[str], bool]:
    if not schedule_obj:
        return None, False
    sid = schedule_obj.get("id")
    ru = SCHEDULE_ID_TO_RU.get(sid, schedule_obj.get("name") or sid)
    return ru, (sid == "remote")

def get_json(url: str, *, params=None, timeout=30, max_retries=5, base_sleep=1.0) -> dict:
    attempt = 0
    while True:
        attempt += 1
        resp = SESSION.get(url, params=params, timeout=timeout)
        if resp.status_code < 400:
            try:
                return resp.json()
            except Exception:
                return {}

        body_text = ""
        try:
            body_text = resp.text or ""
        except Exception:
            pass
        low = body_text.lower()

        if (resp.status_code in (429, 500, 502, 503, 504)) or (resp.status_code == 403 and "captcha" in low):
            if attempt < max_retries:
                time.sleep(base_sleep * (2 ** (attempt - 1)))
                continue
            if url.endswith("/vacancies"):
                return {"items": [], "pages": 0, "found": 0}
            return {}

        try:
            print(f"HTTP {resp.status_code} {resp.url}")
            print("HH error payload:", body_text[:1000])
        except Exception:
            pass
        resp.raise_for_status()

def geocode(query: str, max_retries=4, base_sleep=0.75) -> tuple[Optional[Dict], bool]:
    if not query:
        return None, False
    key = os.getenv("GEOAPIFY_KEY")
    if not key:
        return None, False
    try:
        require("hh", 1)
    except GeoapifyLimitReached:
        return None, True
    params = {"text": query, "limit": 1, "apiKey": key}
    attempt = 0
    while attempt < max_retries:
        attempt += 1
        try:
            r = GEO_SESSION.get("https://api.geoapify.com/v1/geocode/search", params=params, timeout=20)
            count("hh", 1)
        except Exception:
            time.sleep(base_sleep * (2 ** (attempt - 1)))
            continue
        if r.status_code < 400:
            try:
                data = r.json() or {}
                feats = data.get("features") or data.get("results") or []
                if not feats:
                    return None, False
                f0 = feats[0]
                coords = (f0.get("geometry") or {}).get("coordinates")
                if isinstance(coords, list) and len(coords) == 2:
                    lon, lat = coords
                    return {"lat": float(lat), "lng": float(lon)}, False
                lat, lon = f0.get("lat"), f0.get("lon")
                if lat is not None and lon is not None:
                    return {"lat": float(lat), "lng": float(lon)}, False
                return None, False
            except Exception:
                return None, False

        if r.status_code == 429:
            if attempt >= max_retries:
                return None, True
            time.sleep(base_sleep * (2 ** (attempt - 1)))
            continue

        if r.status_code in (500, 502, 503, 504):
            time.sleep(base_sleep * (2 ** (attempt - 1)))
            continue

        return None, False

    return None, False

async def ensure_skill_ids(skill_names: list[str]) -> list[int]:
    if not skill_names:
        return []

    norm: list[str] = []
    seen = set()
    for name in skill_names:
        s = (name or "").strip().lower()
        if not s or s in seen:
            continue
        seen.add(s)
        norm.append(s)

    if not norm:
        return []

    ids: list[int] = []
    async with pool().connection() as conn, conn.cursor() as cur:
        for s in norm:
            await cur.execute(
                """
                INSERT INTO skills (skill_name)
                VALUES (%s)
                ON CONFLICT (skill_name) DO UPDATE
                  SET skill_name = EXCLUDED.skill_name
                RETURNING skill_id
                """,
                (s,),
            )
            (skill_id,) = await cur.fetchone()
            ids.append(int(skill_id))

    return ids

def insert_vacancy(conn: psycopg.Connection, v: Dict) -> bool:
    cur = conn.execute(
        """
        INSERT INTO vacancies
          (title, description, url, salary_min, salary_max, currency, work_format, is_remote,
           employer_name, vacancy_location, vacancy_latitude, vacancy_longitude, skill_ids)
        VALUES
          (%(title)s, %(description)s, %(url)s, %(salary_min)s, %(salary_max)s, %(currency)s,
           %(work_format)s, %(is_remote)s, %(employer_name)s, %(vacancy_location)s,
           %(vacancy_latitude)s, %(vacancy_longitude)s, %(skill_ids)s)
        ON CONFLICT (url) DO UPDATE SET
           title = EXCLUDED.title,
           description = EXCLUDED.description,
           salary_min = EXCLUDED.salary_min,
           salary_max = EXCLUDED.salary_max,
           currency = EXCLUDED.currency,
           work_format = EXCLUDED.work_format,
           is_remote = EXCLUDED.is_remote,
           employer_name = EXCLUDED.employer_name,
           vacancy_location = EXCLUDED.vacancy_location,
           vacancy_latitude = EXCLUDED.vacancy_latitude,
           vacancy_longitude = EXCLUDED.vacancy_longitude,
           skill_ids = EXCLUDED.skill_ids
        """,
        v
    )
    return cur.rowcount >= 1

def normalize_vacancy_detail(vd: dict) -> dict:
    alt_url = vd.get("alternate_url") or vd.get("url")
    if not alt_url:
        return {}

    title = (vd.get("name") or "").strip()
    if not title:
        return {}

    descr = strip_html(vd.get("description"))
    description = descr[:3596] if descr else None

    salary = vd.get("salary") or {}
    smin = salary.get("from")
    smax = salary.get("to")
    cur  = map_currency(salary.get("currency"))

    schedule = vd.get("schedule")
    work_format_ru, is_remote = map_schedule(schedule)

    emp = vd.get("employer") or {}
    employer_name = (emp.get("name") or "").strip() or None

    addr = vd.get("address") or {}
    lat = addr.get("lat")
    lng = addr.get("lng")
    loc_text = addr.get("raw") or (vd.get("area") or {}).get("name")

    ks = vd.get("key_skills") or []
    skill_names = [k.get("name") for k in ks if k.get("name")]

    return {
        "title": title,
        "description": description,
        "url": alt_url,
        "salary_min": int(smin) if smin is not None else None,
        "salary_max": int(smax) if smax is not None else None,
        "currency": cur,
        "work_format": work_format_ru,
        "is_remote": bool(is_remote),
        "employer_name": employer_name,
        "vacancy_location": loc_text,
        "vacancy_latitude": float(lat) if lat is not None else None,
        "vacancy_longitude": float(lng) if lng is not None else None,
        "skill_names": skill_names,
    }

def process_window(conn: psycopg.Connection,
                   w_from: datetime, w_to: datetime,
                   per_page: int,
                   sleep_between: float) -> bool:
    page = 0
    while True:
        data = get_json(
            "https://api.hh.ru/vacancies",
            params={
                "date_from": _iso(w_from),
                "date_to": _iso(w_to),
                "order_by": "publication_time",
                "page": page,
                "per_page": per_page,
                "only_with_salary": False,
            },
            timeout=30
        )
        items = data.get("items") or []
        pages_total = int(data.get("pages") or 0)
        found_total = int(data.get("found") or 0)
        print(f"[{w_from.isoformat()}..{w_to.isoformat()}] page={page+1}/{max(1,pages_total)} found={found_total} items={len(items)}")

        for it in items:
            vj = get_json(f"https://api.hh.ru/vacancies/{it.get('id')}", timeout=30)
            if not vj:
                continue
            v = normalize_vacancy_detail(vj)
            if not v:
                continue
            if v["vacancy_latitude"] is None or v["vacancy_longitude"] is None:
                geo, abort = geocode(v.get("vacancy_location") or "")
                if abort:
                    print("Geoapify soft-cap / 429 → abort HH run")
                    return True
                if geo is None:
                    continue
                v["vacancy_latitude"] = geo["lat"]
                v["vacancy_longitude"] = geo["lng"]
            skill_ids = ensure_skill_ids(conn, v.pop("skill_names", []))
            v["skill_ids"] = skill_ids
            insert_vacancy(conn, v)
            if sleep_between:
                time.sleep(sleep_between)
        page += 1
        if page >= pages_total:
            break
    return False

def run(*, per_page=100, sleep_between=0.15):
    w_to = datetime.now(timezone.utc)
    w_from = w_to - timedelta(hours=24)

    with psycopg.connect(DB_DSN, row_factory=dict_row) as conn:
        abort = process_window(
            conn=conn,
            w_from=w_from,
            w_to=w_to,
            per_page=per_page,
            sleep_between=sleep_between,
        )
        if abort:
            print("HH run stopped due to Geoapify soft-cap/429.")
        else:
            print("HH done.")

if __name__ == "__main__":
    run(per_page=100, sleep_between=0.2)
