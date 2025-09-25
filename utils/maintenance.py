import os
import time
import logging
from typing import List, Tuple
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import re
import requests
import psycopg
from psycopg.rows import tuple_row

_HH_API = "https://api.hh.ru/vacancies/{id}"
_SJ_API = "https://api.superjob.ru/2.0/vacancies/{id}/"

_HH_RE = re.compile(r"hh\.ru/(?:vacancy|vacancies)/(\d+)", re.I)
_SJ_RE_1 = re.compile(r"superjob\.ru/.+?-(\d+)\.html", re.I)
_SJ_RE_2 = re.compile(r"superjob\.ru/(?:vacancies|vakansii)/(\d+)(?:/|\.html|$)", re.I)

LOG = logging.getLogger("maintenance")
MSK = ZoneInfo("Europe/Moscow")

def _dsn() -> str:
    dsn = os.environ.get("DB_DSN")
    if not dsn:
        raise RuntimeError("DB_DSN не задан")
    return dsn

def _requests_session():
    s = requests.Session()
    retry = Retry(
        total=2,
        backoff_factor=0.6,
        status_forcelist=(429, 502, 503, 504),
        allowed_methods=frozenset(["GET", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=256, pool_maxsize=256)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    s.headers.update({
        "User-Agent": os.environ.get("HH_USER_AGENT", "VacancyAgg/0.1"),
        "Accept": "*/*",
        "Connection": "keep-alive",
    })
    return s

def _extract_hh_id(url: str) -> str | None:
    m = _HH_RE.search(url or "")
    return m.group(1) if m else None

def _extract_sj_id(url: str) -> str | None:
    u = url or ""
    m = _SJ_RE_1.search(u) or _SJ_RE_2.search(u)
    return m.group(1) if m else None

def _is_hh_dead(session: requests.Session, hh_id: str, timeout=(3.0, 6.0)) -> bool:
    url = _HH_API.format(id=hh_id)
    resp = session.get(url, timeout=timeout)
    code = resp.status_code
    if code == 404:
        return True
    if code >= 500:
        return False
    if code >= 400:
        return False
    try:
        data = resp.json()
    except Exception:
        return False
    if isinstance(data, dict) and data.get("archived") is True:
        return True
    return False

def _is_sj_dead(session: requests.Session, sj_id: str, timeout=(3.0, 6.0)) -> bool:
    url = _SJ_API.format(id=sj_id)
    headers = {"X-Api-App-Id": os.environ.get("SJ_SECRET_KEY", "")}
    resp = session.get(url, headers=headers, timeout=timeout)
    code = resp.status_code
    if code == 404:
        return True
    if code >= 500:
        return False
    if code >= 400:
        return False
    try:
        data = resp.json()
    except Exception:
        return False
    if isinstance(data, dict) and (data.get("archive") is True or data.get("is_closed") is True):
        return True
    return False

def _fetch_all_vacancies(conn: psycopg.Connection) -> List[Tuple[int, str]]:
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT vacancy_id, url FROM vacancies")
        return list(cur.fetchall())

def _delete_vacancies(conn: psycopg.Connection, bad_ids: List[int]) -> int:
    if not bad_ids:
        return 0
    with conn.cursor() as cur:
        cur.execute("DELETE FROM vacancies WHERE vacancy_id = ANY(%s)", (bad_ids,))
        return cur.rowcount

def _delete_duplicates(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("""
            WITH d AS (
              SELECT vacancy_id, url,
                     ROW_NUMBER() OVER (PARTITION BY url ORDER BY vacancy_id) AS rn
              FROM vacancies
            )
            DELETE FROM vacancies v
            USING d
            WHERE v.vacancy_id = d.vacancy_id AND d.rn > 1
        """)
        return cur.rowcount

def _clean_viewed_old(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("""
            DELETE FROM viewed_vacancies
            WHERE is_liked = FALSE
              AND viewed_at < NOW() - INTERVAL '7 days'
        """)
        return cur.rowcount

def purge_dead_vacancies(max_workers: int | None = None) -> int:
    t0 = time.time()
    max_workers = max_workers or int(os.environ.get("PURGE_CONCURRENCY", "96"))

    with psycopg.connect(_dsn()) as conn:
        rows = _fetch_all_vacancies(conn)
        if not rows:
            LOG.info("purge_dead_vacancies: nothing to do")
            return 0

    hh_items: List[Tuple[int, str]] = []
    sj_items: List[Tuple[int, str]] = []
    for vid, url in rows:
        if "hh.ru" in (url or ""):
            hh_items.append((vid, url))
        elif "superjob.ru" in (url or ""):
            sj_items.append((vid, url))

    LOG.info("purge_dead_vacancies: total=%d (hh=%d, sj=%d)", len(rows), len(hh_items), len(sj_items))

    session = _requests_session()
    bad_ids: List[int] = []
    checked = 0

    def _task_hh(vid: int, url: str) -> tuple[int, bool]:
        hh_id = _extract_hh_id(url)
        if not hh_id:
            return (vid, False)
        try:
            is_dead = _is_hh_dead(session, hh_id)
            return (vid, is_dead)
        except Exception:
            LOG.debug("hh check failed: id=%s url=%s", hh_id, url, exc_info=True)
            return vid, False

    def _task_sj(vid: int, url: str) -> tuple[int, bool]:
        sj_id = _extract_sj_id(url)
        if not sj_id:
            return vid, False
        try:
            is_dead = _is_sj_dead(session, sj_id)
            return vid, is_dead
        except Exception:
            LOG.debug("sj check failed: id=%s url=%s", sj_id, url, exc_info=True)
            return vid, False

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = []
        for vid, url in hh_items:
            futures.append(ex.submit(_task_hh, vid, url))
        for vid, url in sj_items:
            futures.append(ex.submit(_task_sj, vid, url))

        for i, fut in enumerate(as_completed(futures), 1):
            vid, dead = fut.result()
            checked += 1
            if dead:
                bad_ids.append(vid)
            if (i % 500) == 0:
                LOG.info("purge progress: %d/%d, bad=%d", i, len(futures), len(bad_ids))

    removed = 0
    if bad_ids:
        with psycopg.connect(_dsn()) as conn:
            removed = _delete_vacancies(conn, bad_ids)
            conn.commit()

    LOG.info(
        "purge_dead_vacancies: done in %.1fs — checked=%d, to_delete=%d, removed=%d",
        time.time() - t0, checked, len(bad_ids), removed,
    )
    return removed

def _reset_radius_by_updated_at(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE search_profiles
               SET radius_step = 0,
                   updated_at  = NOW()
             WHERE updated_at < NOW() - INTERVAL '7 days'
            """
        )
        return cur.rowcount

def reset_radius_by_updated_at_if_needed() -> int:
    with psycopg.connect(_dsn()) as conn:
        changed = _reset_radius_by_updated_at(conn)
        conn.commit()
        LOG.info("reset_radius_by_updated_at: changed=%s", changed)
        return changed

def delete_duplicates() -> int:
    with psycopg.connect(_dsn()) as conn:
        removed = _delete_duplicates(conn)
        conn.commit()
        LOG.info("delete_duplicates: removed %d duplicates", removed)
        return removed

def clean_viewed_old() -> int:
    with psycopg.connect(_dsn()) as conn:
        removed = _clean_viewed_old(conn)
        conn.commit()
        LOG.info("clean_viewed_old: removed %d old viewed_vacancies", removed)
        return removed