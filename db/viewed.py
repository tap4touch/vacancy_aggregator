from typing import Optional, List, Tuple
from db.pool import pool

async def upsert_view(profile_id: int, vacancy_id: int, is_liked: bool) -> None:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO viewed_vacancies (profile_id, vacancy_id, is_liked)
            VALUES (%s, %s, %s)
            ON CONFLICT (profile_id, vacancy_id) DO UPDATE
              SET is_liked = EXCLUDED.is_liked,
                  viewed_at = NOW()
            """,
            (profile_id, vacancy_id, is_liked),
        )

async def count_favorites(profile_id: int) -> int:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT COUNT(*) FROM viewed_vacancies WHERE profile_id = %s AND is_liked = TRUE",
            (profile_id,),
        )
        (n,) = await cur.fetchone()
        return int(n)

async def get_favorites(profile_id: int) -> List[int]:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            SELECT vacancy_id
            FROM viewed_vacancies
            WHERE profile_id = %s AND is_liked = TRUE
            ORDER BY viewed_at ASC
            """,
            (profile_id,),
        )
        return [int(r[0]) for r in await cur.fetchall()]

async def remove_from_favorites(profile_id: int, vacancy_id: int) -> None:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            UPDATE viewed_vacancies
               SET is_liked = FALSE, viewed_at = NOW()
             WHERE profile_id = %s AND vacancy_id = %s
            """,
            (profile_id, vacancy_id),
        )
