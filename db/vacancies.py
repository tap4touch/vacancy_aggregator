from typing import List, Tuple
from db.pool import pool

async def fetch_candidates_in_bbox(
    *,
    profile_id: int,
    wants_remote_only: bool,
    lat0: float,
    lon0: float,
    dlat: float,
    dlon: float,
) -> List[Tuple]:
    async with pool().connection() as conn, conn.cursor() as cur:
        if wants_remote_only:
            await cur.execute(
                """
                SELECT v.vacancy_id, v.title, v.skill_ids, v.vacancy_latitude, v.vacancy_longitude,
                       v.url, v.salary_min, v.salary_max, v.currency, v.employer_name,
                       v.vacancy_location, v.is_remote, v.description, v.work_format
                FROM vacancies v
                LEFT JOIN viewed_vacancies vv
                  ON vv.profile_id = %s AND vv.vacancy_id = v.vacancy_id
                WHERE vv.vacancy_id IS NULL
                  AND v.is_remote = TRUE
                  AND v.vacancy_latitude  BETWEEN %s - %s AND %s + %s
                  AND v.vacancy_longitude BETWEEN %s - %s AND %s + %s
                """,
                (profile_id, lat0, dlat, lat0, dlat, lon0, dlon, lon0, dlon),
            )
        else:
            await cur.execute(
                """
                SELECT v.vacancy_id, v.title, v.skill_ids, v.vacancy_latitude, v.vacancy_longitude,
                       v.url, v.salary_min, v.salary_max, v.currency, v.employer_name,
                       v.vacancy_location, v.is_remote, v.description, v.work_format
                FROM vacancies v
                LEFT JOIN viewed_vacancies vv
                  ON vv.profile_id = %s AND vv.vacancy_id = v.vacancy_id
                WHERE vv.vacancy_id IS NULL
                  AND v.vacancy_latitude  BETWEEN %s - %s AND %s + %s
                  AND v.vacancy_longitude BETWEEN %s - %s AND %s + %s
                """,
                (profile_id, lat0, dlat, lat0, dlat, lon0, dlon, lon0, dlon),
            )
        rows = await cur.fetchall()
        return list(rows)
