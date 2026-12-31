---
slug: adr-001-pgvector-hybrid-rag
title: "ADR-001: Hybrid Search (pgvector HNSW + PostgreSQL tsvector) with Cross-Encoder Reranking"
doc_type: adr
service_name: platform-global
tags: [adr, pgvector, full-text-search, rrf, reranking]
---

# ADR-001: Hybrid Search with Cross-Encoder Reranking

## Context
Incident runbooks contain both high-entropy exact identifiers (error codes like `ERR_PG_POOL_MAX`, `DEADLOCK_40P01`, `KID_NOT_FOUND_IN_KEYSET`, release tags) and high-level symptom descriptions ("users cannot pay", "stale search catalog"). Pure dense vector retrieval frequently misses exact error codes, whereas pure lexical search misses paraphrased symptoms.

## Decision
1. Store embeddings (`vector(768)`) with an HNSW cosine index alongside a generated `tsvector` GIN index in PostgreSQL 16.
2. Retrieve top-20 candidates from each modality and fuse via Reciprocal Rank Fusion (RRF, `k=60`).
3. Rerank the top-15 fused candidates with a lightweight ONNX Cross-Encoder (`FlashRank`) and pass the top-5 chunks to the LLM.

## Consequences
- Eliminates a separate vector database cluster (single PostgreSQL operational footprint).
- Whether each stage improves Context Recall@5 and MRR over vector-only search is measured, not assumed: see `evals/run_ablation.py --live` and the README.
