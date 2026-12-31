from __future__ import annotations

import json
from pathlib import Path

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from backend.app.llm.embeddings import EmbeddingProvider
from backend.app.rag.chunker import chunk_document
from backend.app.rag.corpus import CorpusDocument, load_corpus
from backend.app.rag.retriever import _vector_literal


class IngestResult(BaseModel):
    documents_ingested: int
    chunks_created: int


async def ingest_documents(
    pool: AsyncConnectionPool,
    embedder: EmbeddingProvider,
    documents: list[CorpusDocument],
    batch_size: int = 16,
) -> IngestResult:
    """Chunk, embed, and upsert corpus documents into PostgreSQL + pgvector."""
    total_chunks = 0

    for doc in documents:
        chunks = chunk_document(doc)
        if not chunks:
            continue

        embeddings: list[list[float]] = []
        for start in range(0, len(chunks), batch_size):
            batch_texts = [c.content for c in chunks[start : start + batch_size]]
            batch_vecs = await embedder.embed_documents(batch_texts)
            embeddings.extend(batch_vecs)

        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO documents (slug, title, doc_type, service_name, metadata)
                    VALUES (%s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (slug) DO UPDATE SET
                        title = EXCLUDED.title,
                        doc_type = EXCLUDED.doc_type,
                        service_name = EXCLUDED.service_name,
                        metadata = EXCLUDED.metadata
                    RETURNING id
                    """,
                    (doc.slug, doc.title, doc.doc_type, doc.service_name, json.dumps(doc.metadata)),
                )
                row = await cur.fetchone()
                document_id = row[0]

                await cur.execute(
                    "DELETE FROM document_chunks WHERE document_id = %s", (document_id,)
                )

                for chunk, vec in zip(chunks, embeddings, strict=True):
                    await cur.execute(
                        """
                        INSERT INTO document_chunks (
                            document_id, chunk_index, content, token_count, metadata, embedding
                        )
                        VALUES (%s, %s, %s, %s, %s::jsonb, %s::vector)
                        """,
                        (
                            document_id,
                            chunk.chunk_index,
                            chunk.content,
                            chunk.token_count,
                            json.dumps(chunk.metadata),
                            _vector_literal(vec),
                        ),
                    )
            await conn.commit()

        total_chunks += len(chunks)

    return IngestResult(documents_ingested=len(documents), chunks_created=total_chunks)


async def ingest_corpus_dir(
    pool: AsyncConnectionPool,
    embedder: EmbeddingProvider,
    corpus_dir: Path | str = Path("data/corpus"),
) -> IngestResult:
    docs = load_corpus(corpus_dir)
    return await ingest_documents(pool=pool, embedder=embedder, documents=docs)
