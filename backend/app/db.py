from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

_pool: AsyncConnectionPool | None = None


async def init_db_pool(database_url: str) -> AsyncConnectionPool:
    global _pool
    _pool = AsyncConnectionPool(conninfo=database_url, min_size=1, max_size=10, open=False)
    await _pool.open(wait=True, timeout=5.0)
    return _pool


async def close_db_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_db_pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("Database connection pool is not initialized")
    return _pool


async def check_db_health() -> bool:
    if _pool is None:
        return False
    try:
        async with _pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1")
                row = await cur.fetchone()
                return row == (1,)
    except Exception as exc:
        logger.warning("Database healthcheck failed: %s", exc)
        return False


@asynccontextmanager
async def db_lifespan(database_url: str, skip_db: bool = False):
    if skip_db:
        yield
        return
    try:
        await init_db_pool(database_url)
    except Exception as exc:
        logger.warning("Database not reachable on startup (continuing degraded): %s", exc)
    try:
        yield
    finally:
        await close_db_pool()
