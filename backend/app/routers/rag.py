from __future__ import annotations

import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from backend.app.config import Settings, get_settings
from backend.app.db import get_db_pool
from backend.app.llm.embeddings import EmbeddingProvider, get_embedding_provider
from backend.app.rag.ingest import ingest_corpus_dir
from backend.app.rag.reranker import get_reranker
from backend.app.rag.retriever import HybridRetriever, SearchMode
from backend.app.schemas import RetrievedChunk

router = APIRouter(prefix="/api/v1", tags=["rag"])


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=2, examples=["ERR_PG_POOL_MAX checkout-api 503"])
    mode: SearchMode = "hybrid_rerank"
    top_k: int = Field(default=5, ge=1, le=20)
    service_name: str | None = None


class SearchResponse(BaseModel):
    query: str
    mode: SearchMode
    total: int
    latency_ms: float
    chunks: list[RetrievedChunk]


class IngestResponse(BaseModel):
    documents_ingested: int
    chunks_created: int
    embedding_provider: str
    embedding_model: str
    latency_ms: float


def get_embedder_dep(
    settings: Annotated[Settings, Depends(get_settings)],
) -> EmbeddingProvider:
    try:
        return get_embedding_provider(settings)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


def get_retriever_dep(
    settings: Annotated[Settings, Depends(get_settings)],
    embedder: Annotated[EmbeddingProvider, Depends(get_embedder_dep)],
) -> HybridRetriever:
    try:
        pool = get_db_pool()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not connected",
        ) from exc
    reranker = get_reranker(settings)
    return HybridRetriever(pool=pool, embedder=embedder, reranker=reranker)


@router.post("/search", response_model=SearchResponse)
async def search_knowledge_base(
    payload: SearchRequest,
    retriever: Annotated[HybridRetriever, Depends(get_retriever_dep)],
) -> SearchResponse:
    start = time.perf_counter()
    chunks = await retriever.search(
        query=payload.query,
        mode=payload.mode,
        top_k=payload.top_k,
        service_name=payload.service_name,
    )
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    return SearchResponse(
        query=payload.query,
        mode=payload.mode,
        total=len(chunks),
        latency_ms=elapsed_ms,
        chunks=chunks,
    )


@router.post("/documents/ingest", response_model=IngestResponse)
async def ingest_corpus_endpoint(
    settings: Annotated[Settings, Depends(get_settings)],
    embedder: Annotated[EmbeddingProvider, Depends(get_embedder_dep)],
) -> IngestResponse:
    try:
        pool = get_db_pool()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not connected",
        ) from exc

    start = time.perf_counter()
    result = await ingest_corpus_dir(
        pool=pool,
        embedder=embedder,
        corpus_dir=Path("data/corpus"),
    )
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    model_name = (
        settings.lmstudio_embedding_model
        if settings.embedding_provider == "lmstudio"
        else settings.embedding_model
    )
    return IngestResponse(
        documents_ingested=result.documents_ingested,
        chunks_created=result.chunks_created,
        embedding_provider=settings.embedding_provider,
        embedding_model=model_name,
        latency_ms=elapsed_ms,
    )
