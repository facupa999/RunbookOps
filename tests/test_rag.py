from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings, get_settings
from backend.app.llm.embeddings import (
    GeminiEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    get_embedding_provider,
)
from backend.app.main import create_app
from backend.app.rag.chunker import chunk_document
from backend.app.rag.corpus import load_corpus
from backend.app.rag.retriever import reciprocal_rank_fusion
from backend.app.routers.rag import get_retriever_dep
from backend.app.schemas import RetrievedChunk


def test_chunk_document_preserves_contextual_headers():
    docs = load_corpus("data/corpus")
    total_chunks = 0
    for doc in docs:
        chunks = chunk_document(doc, max_chars=1200, overlap_chars=150)
        assert len(chunks) >= 1
        for idx, chunk in enumerate(chunks):
            assert chunk.chunk_index == idx
            assert chunk.document_slug == doc.slug
            assert f"Service: {doc.service_name}" in chunk.content
            assert chunk.token_count > 0
        total_chunks += len(chunks)

    assert total_chunks >= 35


def test_reciprocal_rank_fusion_promotes_overlap():
    c1 = RetrievedChunk(
        chunk_id="c1", document_slug="rb-001", document_title="RB 1", content="vector only"
    )
    c2 = RetrievedChunk(
        chunk_id="c2", document_slug="rb-002", document_title="RB 2", content="both modalities"
    )
    c3 = RetrievedChunk(
        chunk_id="c3", document_slug="rb-003", document_title="RB 3", content="lexical only"
    )

    fused = reciprocal_rank_fusion(
        vector_hits=[c1, c2],
        lexical_hits=[c3, c2],
        k=60,
        limit=3,
    )

    assert len(fused) == 3
    # c2 appears in both vector (#2) and lexical (#2) -> highest combined RRF score
    assert fused[0].chunk_id == "c2"
    assert fused[0].vector_rank == 2
    assert fused[0].lexical_rank == 2
    assert fused[0].rrf_score > fused[1].rrf_score


def test_embedding_provider_factory_gemini_and_lmstudio():
    gemini_cfg = Settings(
        embedding_provider="gemini",
        gemini_api_key="test-key",
        embedding_dim=768,
    )
    assert isinstance(get_embedding_provider(gemini_cfg), GeminiEmbeddingProvider)

    lm_cfg = Settings(
        embedding_provider="lmstudio",
        lmstudio_base_url="http://localhost:1234/v1",
        embedding_dim=768,
    )
    assert isinstance(get_embedding_provider(lm_cfg), OpenAICompatibleEmbeddingProvider)

    missing_key_cfg = Settings(embedding_provider="gemini", gemini_api_key=None)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        get_embedding_provider(missing_key_cfg)


class _StubRetriever:
    async def search(self, query: str, mode: str, top_k: int, service_name: str | None = None):
        return [
            RetrievedChunk(
                chunk_id="chunk-1",
                document_slug="rb-001-checkout-pg-pool",
                document_title="RB-001: Checkout API PostgreSQL Connection Pool Exhaustion",
                content=f"Matched {query} in mode={mode}",
                vector_rank=1,
                lexical_rank=1,
                rrf_score=0.032787,
                rerank_score=0.94 if mode == "hybrid_rerank" else None,
            )
        ][:top_k]


def test_search_endpoint_returns_ranked_chunks(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()

    app = create_app()
    app.dependency_overrides[get_retriever_dep] = lambda: _StubRetriever()

    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/search",
            json={
                "query": "ERR_PG_POOL_MAX checkout-api",
                "mode": "hybrid_rerank",
                "top_k": 5,
                "service_name": "checkout-api",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "hybrid_rerank"
    assert body["total"] == 1
    assert body["chunks"][0]["document_slug"] == "rb-001-checkout-pg-pool"
    assert body["chunks"][0]["rerank_score"] == 0.94
    get_settings.cache_clear()
