from typing import List, Tuple
from db.pool import pool

async def fetch_all_skills() -> List[Tuple[int, str]]:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT skill_id, skill_name FROM skills")
        rows = await cur.fetchall()
        return [(int(r[0]), str(r[1])) for r in rows]
