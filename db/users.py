from db.pool import pool
from datetime import datetime, timezone

async def ensure_user(telegram_id: int) -> int:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO users (telegram_id)
            VALUES (%s)
            ON CONFLICT (telegram_id) DO UPDATE SET telegram_id = EXCLUDED.telegram_id
            RETURNING user_id
            """,
            (telegram_id,),
        )
        (user_id,) = await cur.fetchone()
        return int(user_id)

async def is_vip_by_telegram(telegram_id: int) -> bool:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT vip_until FROM users WHERE telegram_id=%s",
            (telegram_id,),
        )
        row = await cur.fetchone()
        if not row:
            return False
        vip_until = row[0]
        if vip_until is None:
            return False
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return vip_until > now