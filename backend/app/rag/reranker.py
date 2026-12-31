from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Protocol, runtime_checkable

from backend.app.config import Settings, get_settings
from backend.app.schemas import RetrievedChunk


@runtime_checkable
class Reranker(Protocol):
    async def rerank(
        self, query: str, chunks: list[RetrievedChunk], top_k: int = 5
    ) -> list[RetrievedChunk]: ...


class NoOpReranker:
    async def rerank(
        self, query: str, chunks: list[RetrievedChunk], top_k: int = 5
    ) -> list[RetrievedChunk]:
        return chunks[:top_k]


class FlashRankReranker:
    """Lightweight ONNX Cross-Encoder reranker (runs on CPU without PyTorch/GPU)."""

    def __init__(self, model_name: str = "ms-marco-MiniLM-L-12-v2") -> None:
        self.model_name = model_name
        self._ranker = None

    def _get_ranker(self):
        if self._ranker is None:
            from flashrank import Ranker

            self._ranker = Ranker(model_name=self.model_name)
        return self._ranker

    def _rerank_sync(
        self, query: str, chunks: list[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        if not chunks:
            return []

        from flashrank import RerankRequest

        ranker = self._get_ranker()
        by_id = {c.chunk_id: c for c in chunks}
        passages = [{"id": c.chunk_id, "text": c.content} for c in chunks]
        results = ranker.rerank(RerankRequest(query=query, passages=passages))

        reranked: list[RetrievedChunk] = []
        for item in results[:top_k]:
            chunk = by_id[str(item["id"])]
            reranked.append(chunk.model_copy(update={"rerank_score": float(item["score"])}))
        return reranked

    async def rerank(
        self, query: str, chunks: list[RetrievedChunk], top_k: int = 5
    ) -> list[RetrievedChunk]:
        return await asyncio.to_thread(self._rerank_sync, query, chunks, top_k)


@lru_cache
def _cached_flashrank() -> FlashRankReranker:
    return FlashRankReranker()


def get_reranker(settings: Settings | None = None) -> Reranker:
    cfg = settings or get_settings()
    if cfg.reranker_provider == "flashrank":
        return _cached_flashrank()
    return NoOpReranker()
