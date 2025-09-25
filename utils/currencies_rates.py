import os
import sys
from datetime import datetime, timezone
from typing import Dict

import requests
from dotenv import load_dotenv
import psycopg
from psycopg.rows import dict_row

API_URL = "https://v6.exchangerate-api.com/v6/{key}/latest/{base}"
BASE = "RUB"

def fetch_rates_to_rub(api_key: str) -> Dict[str, float]:
    url = API_URL.format(key=api_key, base=BASE)
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    payload = r.json()

    if payload.get("result") != "success":
        raise RuntimeError(f"Exchangerate API error: {payload}")

    conv = payload["conversion_rates"]
    rates_to_rub: Dict[str, float] = {}

    rates_to_rub["RUB"] = 1.0

    for cur, rub_to_cur in conv.items():
        if cur == "RUB":
            continue
        if rub_to_cur and rub_to_cur > 0:
            rates_to_rub[cur] = 1.0 / rub_to_cur
    return rates_to_rub

def upsert_rates(dsn: str, rates_to_rub: Dict[str, float]) -> None:
    now = datetime.now(timezone.utc)
    rows = [(cur, float(rate), now) for cur, rate in rates_to_rub.items()]

    sql = """
    INSERT INTO currencies (currency, rate_to_rub, updated_at)
    VALUES (%s, %s, %s)
    ON CONFLICT (currency)
    DO UPDATE SET
        rate_to_rub = EXCLUDED.rate_to_rub,
        updated_at  = EXCLUDED.updated_at
    """
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, rows)
        conn.commit()

def main() -> int:
    load_dotenv()
    dsn = os.getenv("DB_DSN")
    api_key = os.getenv("EXCHANGERATE_KEY")

    if not dsn:
        print("ERROR: DB_DSN is not set in .env", file=sys.stderr)
        return 2
    if not api_key:
        print("ERROR: EXCHANGERATE_KEY is not set in .env", file=sys.stderr)
        return 2

    rates = fetch_rates_to_rub(api_key)
    upsert_rates(dsn, rates)
    print(f"Updated {len(rates)} currency rates.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
