from __future__ import annotations

from typing import Literal

from psycopg_pool import AsyncConnectionPool

from backend.app.llm.embeddings import EmbeddingProvider
from backend.app.rag.reranker import NoOpReranker, Reranker
from backend.app.schemas import RetrievedChunk

SearchMode = Literal["vector", "lexical", "hybrid", "hybrid_rerank"]


def _vector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in embedding) + "]"


def reciprocal_rank_fusion(
    vector_hits: list[RetrievedChunk],
    lexical_hits: list[RetrievedChunk],
    k: int = 60,
    limit: int = 15,
) -> list[RetrievedChunk]:
    """Fuse ranked vector and lexical candidates via Reciprocal Rank Fusion (RRF)."""
    scores: dict[str, float] = {}
    merged: dict[str, RetrievedChunk] = {}

    for rank, chunk in enumerate(vector_hits, start=1):
        scores[chunk.chunk_id] = scores.get(chunk.chunk_id, 0.0) + 1.0 / (k + rank)
        merged[chunk.chunk_id] = chunk.model_copy(update={"vector_rank": rank})

    for rank, chunk in enumerate(lexical_hits, start=1):
        scores[chunk.chunk_id] = scores.get(chunk.chunk_id, 0.0) + 1.0 / (k + rank)
        if chunk.chunk_id in merged:
            merged[chunk.chunk_id] = merged[chunk.chunk_id].model_copy(
                update={"lexical_rank": rank}
            )
        else:
            merged[chunk.chunk_id] = chunk.model_copy(update={"lexical_rank": rank})

    ranked_ids = sorted(scores.keys(), key=lambda cid: scores[cid], reverse=True)[:limit]
    return [
        merged[cid].model_copy(update={"rrf_score": round(scores[cid], 6)})
        for cid in ranked_ids
    ]


class HybridRetriever:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        embedder: EmbeddingProvider,
        reranker: Reranker | None = None,
    ) -> None:
        self.pool = pool
        self.embedder = embedder
        self.reranker: Reranker = reranker or NoOpReranker()

    async def vector_search(
        self,
        query_embedding: list[float],
        limit: int = 20,
        service_name: str | None = None,
    ) -> list[RetrievedChunk]:
        vec_str = _vector_literal(query_embedding)
        sql = """
            SELECT
                dc.id::text AS chunk_id,
                d.slug AS document_slug,
                d.title AS document_title,
                dc.content,
                (1.0 - (dc.embedding <=> %s::vector)) AS similarity
            FROM document_chunks dc
            JOIN documents d ON d.id = dc.document_id
            WHERE (%s::text IS NULL OR d.service_name = %s OR d.service_name = 'platform-global')
            ORDER BY dc.embedding <=> %s::vector ASC
            LIMIT %s
        """
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, (vec_str, service_name, service_name, vec_str, limit))
                rows = await cur.fetchall()

        return [
            RetrievedChunk(
                chunk_id=row[0],
                document_slug=row[1],
                document_title=row[2],
                content=row[3],
                vector_rank=idx,
                rrf_score=round(float(row[4]), 6),
            )
            for idx, row in enumerate(rows, start=1)
        ]

    async def lexical_search(
        self,
        query: str,
        limit: int = 20,
        service_name: str | None = None,
    ) -> list[RetrievedChunk]:
        sql = """
            WITH q AS (
                SELECT websearch_to_tsquery('english', %s) AS tsq
            )
            SELECT
                dc.id::text AS chunk_id,
                d.slug AS document_slug,
                d.title AS document_title,
                dc.content,
                ts_rank_cd(dc.content_tsv, q.tsq) AS lexical_score
            FROM document_chunks dc
            JOIN documents d ON d.id = dc.document_id
            CROSS JOIN q
            WHERE dc.content_tsv @@ q.tsq
              AND (%s::text IS NULL OR d.service_name = %s OR d.service_name = 'platform-global')
            ORDER BY lexical_score DESC
            LIMIT %s
        """
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, (query, service_name, service_name, limit))
                rows = await cur.fetchall()

        return [
            RetrievedChunk(
                chunk_id=row[0],
                document_slug=row[1],
                document_title=row[2],
                content=row[3],
                lexical_rank=idx,
                rrf_score=round(float(row[4]), 6),
            )
            for idx, row in enumerate(rows, start=1)
        ]

    async def search(
        self,
        query: str,
        mode: SearchMode = "hybrid_rerank",
        top_k: int = 5,
        service_name: str | None = None,
        candidate_k: int = 20,
    ) -> list[RetrievedChunk]:
        if mode == "lexical":
            hits = await self.lexical_search(query, limit=top_k, service_name=service_name)
            return hits[:top_k]

        query_embedding = await self.embedder.embed_query(query)
        if mode == "vector":
            hits = await self.vector_search(query_embedding, limit=top_k, service_name=service_name)
            return hits[:top_k]

        vector_hits = await self.vector_search(
            query_embedding, limit=candidate_k, service_name=service_name
        )
        lexical_hits = await self.lexical_search(
            query, limit=candidate_k, service_name=service_name
        )
        fused = reciprocal_rank_fusion(
            vector_hits,
            lexical_hits,
            k=60,
            limit=max(15, top_k * 3),
        )
        if mode == "hybrid":
            return fused[:top_k]

        return await self.reranker.rerank(query=query, chunks=fused, top_k=top_k)
