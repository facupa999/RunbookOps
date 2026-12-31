"""CLI script to chunk, embed, and index the RunbookOps corpus into PostgreSQL + pgvector.

Usage:
    uv run python -m scripts.ingest_corpus
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from backend.app.config import get_settings
from backend.app.llm.embeddings import get_embedding_provider
from backend.app.rag.ingest import ingest_corpus_dir


async def run_ingest(corpus_dir: Path = Path("data/corpus")) -> None:
    settings = get_settings()
    embedder = get_embedding_provider(settings)
    start = time.perf_counter()

    async with AsyncConnectionPool(conninfo=settings.database_url, min_size=1, max_size=4) as pool:
        result = await ingest_corpus_dir(pool=pool, embedder=embedder, corpus_dir=corpus_dir)

    elapsed_ms = (time.perf_counter() - start) * 1000
    print(
        f"Ingested {result.documents_ingested} documents ({result.chunks_created} chunks) "
        f"using provider={settings.embedding_provider} in {elapsed_ms:.0f}ms"
    )


if __name__ == "__main__":
    # psycopg's async mode does not support Windows' default ProactorEventLoop.
    asyncio.run(run_ingest(), loop_factory=asyncio.SelectorEventLoop)
