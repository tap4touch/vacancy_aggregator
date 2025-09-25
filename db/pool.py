import os
from typing import Optional
from psycopg_pool import AsyncConnectionPool

_pool: Optional[AsyncConnectionPool] = None

async def init_pool() -> AsyncConnectionPool:
    dsn = os.environ.get("DB_DSN")
    if not dsn:
        raise RuntimeError("DB_DSN не задан.")
    global _pool
    _pool = AsyncConnectionPool(dsn, min_size=1, max_size=10, num_workers=3, timeout=30)
    await _pool.open()
    return _pool

def pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("DB pool не инициализирован.")
    return _pool

async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
