import os
import json
import time
import re
import html
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Iterable

import requests
from rapidfuzz import fuzz
import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv, find_dotenv

from utils.geoapify_quota import require, count, GeoapifyLimitReached

load_dotenv(find_dotenv())

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("scraper.sj")

API_BASE = "https://api.superjob.ru/2.0"
USER_AGENT = os.getenv("HH_USER_AGENT", "VacancyAgg/0.1 (+tg @...)")
PER_PAGE = 100
DESC_LIMIT = 3596
FUZZ_SKILL_THRESHOLD = 90

HTML_TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
TOKEN_RE = re.compile(r"[A-Za-zА-Яа-я0-9+#\.\-_/]+")

def project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def scrapers_info_path() -> str:
    return os.path.join(project_root(), "scrapers", "scrapers_info.json")

def strip_html(text: str) -> str:
    text = HTML_TAG_RE.sub(" ", text or "")
    text = html.unescape(text)
    return WS_RE.sub(" ", text).strip()

def norm(s: str) -> str:
    return (s or "").strip().lower().replace("ё", "е")

def tokenize(s: str) -> List[str]:
    return [t for t in TOKEN_RE.findall(norm(s)) if t]

def ngrams(tokens: List[str], n: int) -> Iterable[str]:
    if n <= 0 or n > len(tokens):
        return []
    join = " ".join
    return (join(tokens[i:i+n]) for i in range(0, len(tokens) - n + 1))

def norm_currency(code: Optional[str]) -> Optional[str]:
    if not code:
        return None
    c = code.upper()
    if c == "RUR":
        c = "RUB"
    return c[:3] if len(c) > 3 else c

def build_url(obj: Dict[str, Any]) -> str:
    return str(obj.get("link") or "")

def get_coords(obj: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    geo = obj.get("geo") or {}
    lat = geo.get("lat")
    lng = geo.get("lng")
    if lat is not None and lng is not None:
        try:
            return float(lat), float(lng), None
        except Exception:
            pass
    address = obj.get("address")
    town = obj.get("town", {})
    town_title = town.get("title") if isinstance(town, dict) else None
    addr = address or town_title
    return None, None, addr

def geoapify_geocode(session: requests.Session, address: str) -> Optional[Tuple[float, float]]:
    key = os.getenv("GEOAPIFY_KEY")
    if not key or not address:
        return None
    require("sj", 1)

    url = "https://api.geoapify.com/v1/geocode/search"
    params = {"text": address, "apiKey": key, "limit": 1}

    r = session.get(url, params=params, timeout=20)
    count("sj", 1)

    if r.status_code == 429:
        return None
    if r.status_code >= 400:
        return None

    data = r.json() or {}
    feats = data.get("features") or data.get("results") or []
    if feats:
        f0 = feats[0]
        coords = f0.get("geometry", {}).get("coordinates")
        if isinstance(coords, list) and len(coords) == 2:
            lon, lat = coords
            return float(lat), float(lon)
        lat = f0.get("lat"); lon = f0.get("lon")
        if lat is not None and lon is not None:
            return float(lat), float(lon)
    return None

def human_work_format_and_remote(v: Dict[str, Any]) -> Tuple[str, bool]:
    titles: List[str] = []
    remote = False

    def add_title(key: str):
        nonlocal remote
        obj = v.get(key)
        if isinstance(obj, dict):
            t = (obj.get("title") or "").strip()
            if t:
                titles.append(t)
                lt = t.lower()
                if ("удал" in lt) or ("на дому" in lt) or ("remote" in lt) or ("home" in lt):
                    remote = True

    add_title("type_of_work")
    add_title("place_of_work")
    add_title("work_graph")

    wf = " / ".join(titles) if titles else ""
    return wf, remote

def get_all_skills(conn: psycopg.Connection) -> List[Tuple[int, str]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT skill_id, skill_name FROM skills ORDER BY skill_id")
        rows = cur.fetchall()
        return [(int(r["skill_id"]), r["skill_name"]) for r in rows]

def extract_skill_ids_for_description(conn: psycopg.Connection, description: str) -> List[int]:
    desc_tokens = tokenize(description)
    if not desc_tokens:
        return []

    token_set = set(desc_tokens)
    windows_cache: Dict[int, List[str]] = {}

    def windows_for_n(n: int) -> List[str]:
        if n not in windows_cache:
            windows_cache[n] = list(ngrams(desc_tokens, n))
        return windows_cache[n]

    skills = get_all_skills(conn)
    found: List[int] = []

    for sid, sname in skills:
        s_tokens = tokenize(sname)
        n = len(s_tokens)
        if n == 0:
            continue
        if n == 1:
            if s_tokens[0] in token_set:
                found.append(sid)
            continue
        name_norm = " ".join(s_tokens)
        wins = windows_for_n(n)
        best = 0
        for win in wins:
            score = fuzz.WRatio(name_norm, win)
            if score > best:
                best = score
            if score >= FUZZ_SKILL_THRESHOLD:
                found.append(sid)
                break
        log.debug("skill_match sid=%s name=%r best=%s", sid, sname, best)
    return found

def upsert_vacancy(conn: psycopg.Connection, v: Dict[str, Any]) -> Optional[int]:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO vacancies
                (title, description, url, salary_min, salary_max, currency,
                 work_format, is_remote, employer_name, vacancy_location,
                 vacancy_latitude, vacancy_longitude, skill_ids)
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
            RETURNING vacancy_id
            """,
            v,
        )
        row = cur.fetchone()
        conn.commit()
        if not row:
            return None
        vid = row["vacancy_id"] if isinstance(row, dict) else row[0]
        return int(vid) if vid is not None else None

def sj_session() -> requests.Session:
    sess = requests.Session()
    sess.headers.update({
        "User-Agent": USER_AGENT,
        "X-Api-App-Id": (os.getenv("SJ_SECRET_KEY") or "").strip(),
        "Accept": "application/json",
    })
    return sess

def throttle(per_min: int, timestamps: List[float]):
    now = time.monotonic()
    timestamps.append(now)
    one_min_ago = now - 60.0
    while timestamps and timestamps[0] < one_min_ago:
        timestamps.pop(0)
    if len(timestamps) >= per_min:
        sleep_for = 60.0 - (now - timestamps[0]) + 0.02
        if sleep_for > 0:
            log.debug("sleeping %.2fs (per_min=%s)", sleep_for, per_min)
            time.sleep(sleep_for)

def load_scrapers_info(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        data = {
            "geoapify_soft_cap": 3000,
            "geoapify_usage_date": datetime.now(timezone.utc).date().isoformat(),
            "geoapify_usage": 0,
            "hh_last_run": None,
            "sj_last_run": None,
            "sj_rate_limit_per_min": 120
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        log.info("scrapers_info.json created at %s", path)
        return data
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def get_db_dsn() -> str:
    dsn = os.getenv("DB_DSN")
    if not dsn:
        raise RuntimeError("DB_DSN is not set in .env")
    return dsn

def fetch_vacancies_last_24h(sess: requests.Session, per_min: int = 120) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    page = 0
    stamps: List[float] = []
    while True:
        throttle(per_min, stamps)
        params = {
            "count": PER_PAGE,
            "page": page,
            "period": 1,
        }
        log.info("GET %s/vacancies page=%s", API_BASE, page)
        r = sess.get(f"{API_BASE}/vacancies/", params=params, timeout=30)
        if r.status_code in (429, 503):
            log.warning("SJ %s: backing off 1s", r.status_code)
            time.sleep(1.0)
            continue
        r.raise_for_status()
        data = r.json() or {}
        objs = data.get("objects") or []
        results.extend(objs)
        log.info("page=%s: fetched=%s, total=%s, more=%s", page, len(objs), len(results), data.get("more"))
        if not data.get("more"):
            break
        page += 1
        if page > 500:
            log.warning("page limit reached (>%s), stopping pagination", page)
            break
    return results

def normalize_one(sess: requests.Session, raw: Dict[str, Any], conn: psycopg.Connection) -> Optional[int]:
    title = (raw.get("profession") or "").strip()
    if not title:
        log.debug("skip: empty title")
        return None

    url = build_url(raw)
    if not url:
        log.debug("skip: empty url")
        return None

    desc = strip_html(str(raw.get("candidat") or ""))
    employer = (raw.get("firm_name") or (raw.get("client") or {}).get("title") or None)
    payment_from = raw.get("payment_from")
    payment_to = raw.get("payment_to")
    currency = norm_currency(raw.get("currency"))

    work_format, is_remote = human_work_format_and_remote(raw)

    lat, lon, addr_for_geocode = get_coords(raw)
    if lat is None or lon is None:
        if addr_for_geocode:
            try:
                loc = geoapify_geocode(sess, addr_for_geocode)
            except GeoapifyLimitReached:
                raise
            if loc:
                lat, lon = loc

    if lat is None or lon is None:
        log.debug("skip: no coords (%r)", raw.get("address") or raw.get("town"))
        return None

    location_human = None
    town = raw.get("town")
    if isinstance(town, dict):
        location_human = town.get("title") or None
    if not location_human:
        location_human = raw.get("address") or None

    skill_ids = extract_skill_ids_for_description(conn, desc)

    v = {
        "title": title,
        "description": desc[:DESC_LIMIT] if desc else None,
        "url": url,
        "salary_min": int(payment_from) if payment_from else None,
        "salary_max": int(payment_to) if payment_to else None,
        "currency": currency,
        "work_format": work_format or None,
        "is_remote": bool(is_remote),
        "employer_name": employer,
        "vacancy_location": location_human,
        "vacancy_latitude": round(float(lat), 6),
        "vacancy_longitude": round(float(lon), 6),
        "skill_ids": skill_ids,
    }
    vid = upsert_vacancy(conn, v)
    log.debug("upserted vacancy id=%s url=%s", vid, url)
    return vid

def run(per_min: int | None = None, sleep_between: float = 0.0):
    info_path = scrapers_info_path()
    info = load_scrapers_info(info_path)

    sj_key = os.getenv("SJ_SECRET_KEY")
    if not sj_key:
        raise RuntimeError("SJ_SECRET_KEY is not set in .env")
    log.info("Start SuperJob scraper. per_min=%s", per_min or info.get("sj_rate_limit_per_min") or 120)

    per_min = int(per_min or info.get("sj_rate_limit_per_min") or 120)

    inserted = 0
    skipped_no_coords = 0
    errors = 0

    with psycopg.connect(get_db_dsn(), row_factory=dict_row, autocommit=False) as conn:
        with sj_session() as sess:
            items = fetch_vacancies_last_24h(sess, per_min=per_min)
            log.info("fetched total objects: %s", len(items))
            for i, obj in enumerate(items, 1):
                try:
                    vid = normalize_one(sess, obj, conn)
                    if vid:
                        inserted += 1
                    else:
                        skipped_no_coords += 1
                    if sleep_between > 0:
                        time.sleep(sleep_between)
                    if i % 100 == 0:
                        log.info("processed=%s, inserted=%s, skipped_no_coords=%s", i, inserted, skipped_no_coords)
                except GeoapifyLimitReached:
                    log.info("SJ Geoapify soft-cap reached — stopping SJ run.")
                    break
                except Exception as e:
                    conn.rollback()
                    errors += 1
                    log.exception("normalize_one failed: %s", e)

    info["sj_last_run"] = datetime.now(timezone.utc).isoformat()
    if "sj_rate_limit_per_min" not in info:
        info["sj_rate_limit_per_min"] = per_min

    log.info("SJ done. inserted=%s skipped_no_coords=%s errors=%s", inserted, skipped_no_coords, errors)
    print(f"SJ done. Inserted: {inserted}, skipped_no_coords: {skipped_no_coords}, errors: {errors}")

if __name__ == "__main__":
    run()
