"""The retrieval SQL against real PostgreSQL + pgvector. Only the embedding model is replaced."""

from __future__ import annotations

import asyncio

import pytest
from psycopg_pool import AsyncConnectionPool

from backend.app.rag.ingest import ingest_corpus_dir
from backend.app.rag.retriever import HybridRetriever
from tests.integration.test_incident_flow import HashEmbedder


@pytest.fixture
def search(database_url: str):
    """Run one search over the ingested corpus and return its chunks."""

    def run(query: str, **options):
        async def ingest_and_search():
            async with AsyncConnectionPool(database_url, min_size=1, max_size=2) as pool:
                await ingest_corpus_dir(pool, HashEmbedder())
                return await HybridRetriever(pool, HashEmbedder()).search(query, **options)

        return asyncio.run(ingest_and_search(), loop_factory=asyncio.SelectorEventLoop)

    return run


def test_full_text_finds_an_exact_error_code(search):
    chunks = search("KID_NOT_FOUND_IN_KEYSET", mode="lexical")

    assert {"rb-004-auth-jwks-stale", "pm-003-auth-jwks-rotation-outage"} <= {
        c.document_slug for c in chunks
    }


def test_full_text_requires_every_word_of_the_query(search):
    """websearch_to_tsquery joins words with AND, so one absent word leaves full text empty."""
    assert search("KID_NOT_FOUND_IN_KEYSET", mode="lexical")
    assert search("KID_NOT_FOUND_IN_KEYSET xylophone", mode="lexical") == []


def test_vector_search_orders_by_cosine_similarity(search):
    chunks = search("Redis memory eviction in inventory-service", mode="vector", top_k=5)

    scores = [c.rrf_score for c in chunks]  # vector mode reports the similarity here
    assert len(chunks) == 5
    assert scores == sorted(scores, reverse=True)
    assert scores[0] > 0


def test_service_filter_keeps_only_that_service_and_global_documents(search):
    chunks = search("rollback after deploy", mode="hybrid", service_name="auth-gateway", top_k=20)

    allowed = ("auth-gateway", "platform-global")
    services = {c.content.splitlines()[1].split("|")[0] for c in chunks}
    assert chunks
    assert services <= {f"Service: {name} " for name in allowed}


def test_hybrid_puts_first_what_both_searches_found(search):
    top = search("KID_NOT_FOUND_IN_KEYSET", mode="hybrid")[0]

    assert top.vector_rank is not None
    assert top.lexical_rank is not None
