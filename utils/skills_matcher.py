import argparse
import os
import sys
import unicodedata
from typing import Iterable, List, Tuple, Dict, Any, Optional

from rapidfuzz import fuzz, process
import psycopg
from dotenv import load_dotenv

DEFAULT_TOP_K = 20
DEFAULT_MIN_SCORE = 50


def _normalize(s: str) -> str:
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("Ё", "Е").replace("ё", "е")
    s = s.lower().strip()
    out = []
    prev_space = False
    for ch in s:
        if ch.isspace():
            if not prev_space:
                out.append(" ")
            prev_space = True
        else:
            out.append(ch)
            prev_space = False
    return "".join(out)


def suggest_skills(
    query: str,
    skills: Iterable[Tuple[int, str]],
    *,
    top_k: int = DEFAULT_TOP_K,
    min_score: int = DEFAULT_MIN_SCORE,
    tie_break_alpha: bool = True,
) -> List[Dict[str, Any]]:
    ids: List[int] = []
    names: List[str] = []
    for sid, sname in skills:
        if not sname:
            continue
        ids.append(int(sid))
        names.append(str(sname))

    if not names:
        return []

    matches = process.extract(
        _normalize(query),
        names,
        scorer=fuzz.WRatio,
        processor=_normalize,
        limit=None,
        score_cutoff=min_score,
    )
    results: List[Dict[str, Any]] = [
        {"skill_id": ids[idx], "skill_name": names[idx], "score": int(round(score))}
        for _, score, idx in matches
    ]
    if not results:
        return []

    norm_query = _normalize(query)

    def is_exact(name: str) -> bool:
        return _normalize(name) == norm_query

    results.sort(
        key=lambda r: (
            -r["score"],
            0 if is_exact(r["skill_name"]) else 1,
            r["skill_name"].lower() if tie_break_alpha else "",
        )
    )
    return results[:top_k]


def load_skills_from_db(dsn: str, sql: str = "select skill_id, skill_name from skills") -> List[Tuple[int, str]]:
    pairs: List[Tuple[int, str]] = []
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            for sid, name in cur:
                if name:
                    pairs.append((int(sid), str(name)))
    return pairs


def _load_dsn() -> Optional[str]:
    if load_dotenv is not None:
        try:
            load_dotenv()
        except Exception:
            pass
    return os.environ.get("DB_DSN")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Подсказки навыков из БД: топ-20 по RapidFuzz WRatio (порог 50)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("query", nargs="?", default=None, help="Запрос: 'python' или 'работа с документами'")
    p.add_argument("--dsn", type=str, default=None, help="PostgreSQL DSN (или выставьте DB_DSN в окружении/.env)")
    p.add_argument("--sql", type=str, default="select skill_id, skill_name from skills", help="SQL выборки навыков")
    p.add_argument("--top", type=int, default=DEFAULT_TOP_K, help="Сколько результатов вернуть")
    p.add_argument("--min-score", type=int, default=DEFAULT_MIN_SCORE, help="Порог (0..100)")
    p.add_argument("--no-alpha-tie-break", action="store_true", help="Отключить алфавитный тай-брейк")
    args = p.parse_args(argv)

    query = args.query or input("Введите навык/фразу: ").strip()
    if not query:
        print("Пустой запрос.", file=sys.stderr)
        return 1

    dsn = args.dsn or _load_dsn()
    if not dsn:
        print("DSN не задан. Укажите --dsn или переменную окружения DB_DSN (можно в .env).", file=sys.stderr)
        return 2

    try:
        skills = load_skills_from_db(dsn, sql=args.sql)
    except Exception as e:
        print(f"Не удалось прочитать навыки из БД: {e}", file=sys.stderr)
        return 3

    if not skills:
        print("В таблице skills нет данных.", file=sys.stderr)
        return 4

    res = suggest_skills(
        query=query,
        skills=skills,
        top_k=args.top,
        min_score=args.min_score,
        tie_break_alpha=not args.no_alpha_tie_break,
    )

    for r in res:
        print(f"{r['skill_id']}\t{r['skill_name']}\t{r['score']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
