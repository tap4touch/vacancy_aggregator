import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from scrapers import hh as hh_scraper
from scrapers import superjob as sj_scraper
from utils.currencies_rates import main as currencies_update
from utils.geoapify_quota import set_last_run
from utils.maintenance import purge_dead_vacancies, reset_radius_by_updated_at_if_needed, delete_duplicates, clean_viewed_old

LOG = logging.getLogger("daily_jobs")
MSK = ZoneInfo("Europe/Moscow")

TARGET_HOUR = 2
TARGET_MINUTE = 17

def _next_target(now_msk: datetime) -> datetime:
    today_target = now_msk.replace(hour=TARGET_HOUR, minute=TARGET_MINUTE, second=0, microsecond=0)
    if now_msk < today_target:
        return today_target
    return today_target + timedelta(days=1)

async def _sleep_until_target():
    now = datetime.now(MSK)
    target = _next_target(now)
    delta = (target - now).total_seconds()
    LOG.info("daily_jobs: next run at %s (in %.0f sec)", target.isoformat(), delta)
    await asyncio.sleep(max(1.0, delta))

async def daily_loop():
    while True:
        await _sleep_until_target()
        LOG.info("daily_jobs: START batch at %s", datetime.now(MSK).isoformat())
        try:
            try:
                delete_duplicates()
            except Exception:
                LOG.exception("maintenance: delete_duplicates failed")
            try:
                clean_viewed_old()
            except Exception:
                LOG.exception("maintenance: clean_viewed_old failed")
            try:
                purge_dead_vacancies()
            except Exception:
                LOG.exception("maintenance: purge failed")
            try:
                reset_radius_by_updated_at_if_needed()
            except Exception:
                LOG.exception("weekly reset failed")

            try:
                rc = currencies_update()
                if rc != 0:
                    LOG.error("currencies exited with code %s", rc)
            except Exception:
                LOG.exception("currencies failed")

            try:
                hh_scraper.run()
                set_last_run("hh")
            except Exception:
                LOG.exception("hh failed")

            try:
                sj_scraper.run()
                set_last_run("sj")
            except Exception:
                LOG.exception("sj failed")

        finally:
            LOG.info("daily_jobs: END batch at %s", datetime.now(MSK).isoformat())

def start_daily_jobs():
    asyncio.create_task(daily_loop())
