from typing import Dict
from db.pool import pool

async def get_rates_map() -> Dict[str, float]:
    async with pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT currency, rate_to_rub FROM currencies")
            rows = await cur.fetchall()
            return {row[0].upper(): float(row[1]) for row in rows}
