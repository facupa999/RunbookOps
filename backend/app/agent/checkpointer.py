from __future__ import annotations

import logging
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

_checkpointer: Any = None
_pool: AsyncConnectionPool | None = None


async def init_checkpointer(database_url: str | None) -> Any:
    """Keep graph state in PostgreSQL, or in memory when there is no database to use.

    AsyncPostgresSaver needs its own pool: its migrations only run under autocommit and it reads
    rows as dicts, while the rest of the app uses transactions and tuple rows. A failing setup
    raises, because falling back to memory would silently lose pending approvals on restart.
    """
    global _checkpointer, _pool
    if database_url is None:
        _checkpointer = MemorySaver()
        return _checkpointer

    _pool = AsyncConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=5,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await _pool.open(wait=True, timeout=5.0)
    _checkpointer = AsyncPostgresSaver(_pool)
    await _checkpointer.setup()
    logger.info("Initialized LangGraph AsyncPostgresSaver checkpointer")
    return _checkpointer


def get_checkpointer() -> Any:
    global _checkpointer
    if _checkpointer is None:
        _checkpointer = MemorySaver()
    return _checkpointer


async def close_checkpointer() -> None:
    global _checkpointer, _pool
    _checkpointer = None
    if _pool is not None:
        await _pool.close()
        _pool = None
