from typing import Optional, Dict, Any

from db.pool import pool

async def upsert_profile(
    telegram_id: int,
    slot: int,
    profile_title: str | None,
    consider_other_locations: bool,
    profile_location: str | None,
    profile_latitude: float | None,
    profile_longitude: float | None,
    wants_remote_only: bool,
    min_salary: int | None,
    skill_ids: list[int],
) -> int:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT user_id FROM users WHERE telegram_id=%s", (telegram_id,))
        row = await cur.fetchone()
        if not row:
            await cur.execute("INSERT INTO users (telegram_id) VALUES (%s) RETURNING user_id", (telegram_id,))
            row = await cur.fetchone()
        user_id = int(row[0])

        await cur.execute(
            """
            INSERT INTO search_profiles
              (user_id, slot, profile_title, consider_other_locations, profile_location,
               profile_latitude, profile_longitude, wants_remote_only, min_salary, skill_ids, updated_at)
            VALUES
              (%s, %s, %s, %s, %s,
               %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (user_id, slot) DO UPDATE SET
              profile_title = EXCLUDED.profile_title,
              consider_other_locations = EXCLUDED.consider_other_locations,
              profile_location = EXCLUDED.profile_location,
              profile_latitude = EXCLUDED.profile_latitude,
              profile_longitude = EXCLUDED.profile_longitude,
              wants_remote_only = EXCLUDED.wants_remote_only,
              min_salary = EXCLUDED.min_salary,
              skill_ids = EXCLUDED.skill_ids,
              updated_at = NOW()
            RETURNING profile_id
            """,
            (
                user_id, slot, profile_title, consider_other_locations, profile_location,
                profile_latitude, profile_longitude, wants_remote_only, min_salary, skill_ids,
            ),
        )
        pid_row = await cur.fetchone()
        await conn.commit()
        return int(pid_row[0])

async def get_profile_summary(user_id: int, slot: int) -> Optional[Dict[str, Any]]:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            SELECT profile_id,
                   profile_title,
                   profile_location,
                   consider_other_locations,
                   wants_remote_only,
                   min_salary
            FROM search_profiles
            WHERE user_id = %s AND slot = %s
            """,
            (user_id, slot),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return {
            "profile_id": int(row[0]),
            "profile_title": row[1],
            "profile_location": row[2],
            "consider_other_locations": bool(row[3]),
            "wants_remote_only": bool(row[4]),
            "min_salary": row[5],
        }

async def get_profile_full(user_id: int, slot: int) -> Optional[Dict[str, Any]]:
    async with pool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            SELECT profile_id, profile_title, profile_location, profile_latitude, profile_longitude,
                   consider_other_locations, wants_remote_only, min_salary, skill_ids, radius_step
            FROM search_profiles
            WHERE user_id = %s AND slot = %s
            """,
            (user_id, slot),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return {
            "profile_id": int(row[0]),
            "profile_title": row[1] or "",
            "profile_location": row[2],
            "profile_latitude": float(row[3]) if row[3] is not None else None,
            "profile_longitude": float(row[4]) if row[4] is not None else None,
            "consider_other_locations": bool(row[5]),
            "wants_remote_only": bool(row[6]),
            "min_salary": row[7],
            "skill_ids": list(row[8] or []),
            "radius_step": int(row[9] or 0),
        }

async def bump_radius_step(profile_id: int, consider_other_locations: bool) -> int:
    async with pool().connection() as conn, conn.cursor() as cur:
        if consider_other_locations:
            await cur.execute(
                """
                UPDATE search_profiles
                   SET radius_step = radius_step + 1
                 WHERE profile_id = %s
                 RETURNING radius_step
                """,
                (profile_id,),
            )
        else:
            await cur.execute(
                """
                UPDATE search_profiles
                   SET radius_step = CASE WHEN radius_step < 1 THEN radius_step + 1 ELSE radius_step END
                 WHERE profile_id = %s
                 RETURNING radius_step
                """,
                (profile_id,),
            )
        (rs,) = await cur.fetchone()
        await conn.commit()
        return int(rs)
