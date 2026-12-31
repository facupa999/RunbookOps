"""Run the retrieval ablation: vector only, full text only, hybrid (RRF) and hybrid + reranker.

Usage:
    # Simulated: hashed trigram vectors and BM25 in memory. No PostgreSQL, no embedding model.
    # A regression check for CI; its numbers say nothing about the real system.
    uv run python -m evals.run_ablation --no-flashrank

    # Live: PostgreSQL + pgvector, the configured embedding model and FlashRank.
    # Needs a seeded and ingested database.
    uv run python -m evals.run_ablation --live
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from backend.app.rag.chunker import chunk_document
from backend.app.rag.corpus import load_corpus
from backend.app.rag.reranker import FlashRankReranker, NoOpReranker, Reranker
from backend.app.rag.retriever import HybridRetriever, SearchMode, reciprocal_rank_fusion
from backend.app.schemas import RetrievedChunk
from evals.metrics import (
    GoldenCase,
    context_recall_at_k,
    load_golden_dataset,
    reciprocal_rank_at_k,
)


class ModeMetrics(BaseModel):
    mode: str
    cases_evaluated: int
    context_recall_at_5: float
    mrr_at_5: float
    right_document_first: int  # cases whose top result comes from an expected document
    lexical_recall_at_5: float
    semantic_recall_at_5: float
    p50_latency_ms: float
    p95_latency_ms: float
    misses: list[str]  # cases where an expected document was not in the top 5


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def _dense_trigram_vector(text: str, dim: int = 256) -> list[float]:
    """Deterministic character-trigram projection simulating dense semantic-only vectors."""
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    vec = [0.0] * dim
    for i in range(max(0, len(cleaned) - 2)):
        tri = cleaned[i : i + 3]
        idx = int(hashlib.md5(tri.encode("utf-8")).hexdigest()[:8], 16) % dim
        vec[idx] += 1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec] if norm > 0 else vec


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class OfflineHybridRetriever:
    """In-memory corpus retriever for deterministic $0 CI ablation benchmarks."""

    def __init__(
        self,
        corpus_dir: Path | str = Path("data/corpus"),
        reranker: Reranker | None = None,
    ) -> None:
        self.reranker: Reranker = reranker or NoOpReranker()
        self._chunks: list[RetrievedChunk] = []
        self._chunk_services: list[str] = []
        self._dense_vecs: list[list[float]] = []
        self._doc_tokens: list[Counter[str]] = []
        self._doc_lens: list[int] = []
        self._df: Counter[str] = Counter()

        docs = load_corpus(corpus_dir)
        for doc in docs:
            for ch in chunk_document(doc):
                cid = f"{doc.slug}#{ch.chunk_index}"
                self._chunks.append(
                    RetrievedChunk(
                        chunk_id=cid,
                        document_slug=doc.slug,
                        document_title=doc.title,
                        content=ch.content,
                    )
                )
                self._chunk_services.append(doc.service_name)
                self._dense_vecs.append(_dense_trigram_vector(ch.content))
                toks = _tokenize(ch.content)
                counts = Counter(toks)
                self._doc_tokens.append(counts)
                self._doc_lens.append(len(toks))
                for tok in counts:
                    self._df[tok] += 1

        self._avgdl = sum(self._doc_lens) / max(1, len(self._doc_lens))
        self._n = len(self._chunks)

    def _bm25_score(self, query_tokens: list[str], idx: int, k1: float = 1.5, b: float = 0.75):
        tf_map = self._doc_tokens[idx]
        dl = self._doc_lens[idx]
        score = 0.0
        for tok in query_tokens:
            tf = tf_map.get(tok, 0)
            if tf == 0:
                continue
            df = self._df.get(tok, 0)
            idf = math.log((self._n - df + 0.5) / (df + 0.5) + 1.0)
            denom = tf + k1 * (1.0 - b + b * (dl / max(1.0, self._avgdl)))
            score += idf * (tf * (k1 + 1.0)) / denom
        return score

    async def search(
        self,
        query: str,
        mode: SearchMode = "hybrid_rerank",
        top_k: int = 5,
        service_name: str | None = None,
        candidate_k: int = 20,
    ) -> list[RetrievedChunk]:
        allowed = [
            i
            for i in range(self._n)
            if service_name is None
            or self._chunk_services[i] in (service_name, "platform-global")
        ]

        q_vec = _dense_trigram_vector(query)
        vec_scored = sorted(
            ((_cosine(q_vec, self._dense_vecs[i]), i) for i in allowed),
            reverse=True,
        )[:candidate_k]
        vector_hits = [
            self._chunks[i].model_copy(update={"vector_rank": rank, "rrf_score": round(score, 6)})
            for rank, (score, i) in enumerate(vec_scored, start=1)
        ]

        if mode == "vector":
            return vector_hits[:top_k]

        q_toks = _tokenize(query)
        lex_scored = [
            (self._bm25_score(q_toks, i), i)
            for i in allowed
        ]
        lex_scored = sorted((pair for pair in lex_scored if pair[0] > 0), reverse=True)[
            :candidate_k
        ]
        lexical_hits = [
            self._chunks[i].model_copy(update={"lexical_rank": rank, "rrf_score": round(score, 6)})
            for rank, (score, i) in enumerate(lex_scored, start=1)
        ]

        if mode == "lexical":
            return lexical_hits[:top_k]

        fused = reciprocal_rank_fusion(
            vector_hits,
            lexical_hits,
            k=60,
            limit=max(15, top_k * 3),
        )
        if mode == "hybrid":
            return fused[:top_k]

        return await self.reranker.rerank(query=query, chunks=fused, top_k=top_k)


async def evaluate_mode(
    retriever: Any,
    cases: list[GoldenCase],
    mode: SearchMode,
    top_k: int = 5,
) -> ModeMetrics:
    recalls: list[float] = []
    mrrs: list[float] = []
    lex_recalls: list[float] = []
    sem_recalls: list[float] = []
    latencies: list[float] = []
    misses: list[str] = []

    for case in cases:
        start = time.perf_counter()
        chunks = await retriever.search(
            query=case.query,
            mode=mode,
            top_k=top_k,
            service_name=None,  # Full-corpus retrieval makes ablation harder & more realistic
        )
        latencies.append((time.perf_counter() - start) * 1000)

        slugs = [c.document_slug for c in chunks]
        rec = context_recall_at_k(slugs, case.expected_doc_slugs, k=top_k)
        rr = reciprocal_rank_at_k(slugs, case.expected_doc_slugs, k=top_k)
        recalls.append(rec)
        mrrs.append(rr)
        if rec < 1.0:
            misses.append(case.id)
        if case.category == "lexical":
            lex_recalls.append(rec)
        elif case.category == "semantic":
            sem_recalls.append(rec)

    latencies.sort()
    p95_idx = min(len(latencies) - 1, int(len(latencies) * 0.95))

    return ModeMetrics(
        mode=mode,
        cases_evaluated=len(cases),
        context_recall_at_5=round(sum(recalls) / len(recalls), 4),
        mrr_at_5=round(sum(mrrs) / len(mrrs), 4),
        right_document_first=sum(rr == 1.0 for rr in mrrs),
        lexical_recall_at_5=round(sum(lex_recalls) / max(1, len(lex_recalls)), 4),
        semantic_recall_at_5=round(sum(sem_recalls) / max(1, len(sem_recalls)), 4),
        p50_latency_ms=round(latencies[len(latencies) // 2], 2),
        p95_latency_ms=round(latencies[p95_idx], 2),
        misses=misses,
    )


def format_markdown_table(results: list[ModeMetrics]) -> str:
    labels = {
        "vector": "Baseline (Vector-Only)",
        "lexical": "Full-Text Only",
        "hybrid": "Hybrid Search (RRF)",
        "hybrid_rerank": "Hybrid RRF + Reranker",
    }
    header = (
        "| Retrieval Strategy | Right document first | Context Recall@5 | MRR@5 | "
        "Lexical Recall@5 | Semantic Recall@5 | p50 / p95 Latency |"
    )
    lines = [
        header,
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in results:
        label = labels.get(r.mode, r.mode)
        lines.append(
            f"| **{label}** | {r.right_document_first}/{r.cases_evaluated} | "
            f"{r.context_recall_at_5:.1%} | {r.mrr_at_5:.3f} | "
            f"{r.lexical_recall_at_5:.1%} | {r.semantic_recall_at_5:.1%} | "
            f"{r.p50_latency_ms:.0f} / {r.p95_latency_ms:.0f} ms |"
        )
    return "\n".join(lines)


async def _evaluate(
    retriever: Any, cases: list[GoldenCase], use_flashrank: bool
) -> tuple[list[ModeMetrics], dict[str, int]]:
    modes: list[SearchMode] = ["vector", "lexical", "hybrid"]
    if use_flashrank:  # without it "hybrid_rerank" is "hybrid" under another name
        modes.append("hybrid_rerank")
    await retriever.search(query="warm-up", mode=modes[-1])  # model loading is not query latency
    results = [await evaluate_mode(retriever, cases, mode) for mode in modes]

    no_text_match: Counter[str] = Counter()
    for case in cases:
        if not await retriever.search(query=case.query, mode="lexical", top_k=1):
            no_text_match[case.category] += 1
    return results, dict(no_text_match)


async def run_ablation(*, live: bool = False, use_flashrank: bool = True) -> list[ModeMetrics]:
    cases = load_golden_dataset()
    reranker: Reranker = FlashRankReranker() if use_flashrank else NoOpReranker()

    if live:
        from psycopg_pool import AsyncConnectionPool

        from backend.app.config import get_settings
        from backend.app.llm.embeddings import get_embedding_provider

        settings = get_settings()
        embedder = get_embedding_provider(settings)
        embeddings = f"{settings.embedding_provider}/{embedder.model}"
        async with AsyncConnectionPool(conninfo=settings.database_url, min_size=1, max_size=4) as p:
            retriever = HybridRetriever(pool=p, embedder=embedder, reranker=reranker)
            results, no_text_match = await _evaluate(retriever, cases, use_flashrank)
    else:
        embeddings = "none (hashed character trigrams)"
        offline = OfflineHybridRetriever(reranker=reranker)
        results, no_text_match = await _evaluate(offline, cases, use_flashrank)

    report = {
        "kind": "live" if live else "simulated",
        "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        "cases": len(cases),
        "embeddings": embeddings,
        "reranker": reranker.model_name if use_flashrank else None,
        "queries_without_full_text_match": no_text_match,
        "modes": [r.model_dump() for r in results],
    }
    output_path = Path("evals/results") / f"ablation_{report['kind']}.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    return results


def main() -> None:
    logging.basicConfig(level=logging.WARNING)  # flashrank would log every HTTP request
    parser = argparse.ArgumentParser(description="Run RunbookOps RAG Ablation Benchmark")
    parser.add_argument("--live", action="store_true", help="Run against live PostgreSQL+pgvector")
    parser.add_argument(
        "--no-flashrank",
        action="store_true",
        help="Skip ONNX FlashRank weights (fast deterministic CI check)",
    )
    args = parser.parse_args()

    results = asyncio.run(
        run_ablation(live=args.live, use_flashrank=not args.no_flashrank),
        loop_factory=asyncio.SelectorEventLoop,  # psycopg rejects Windows' default loop
    )
    kind = "live" if args.live else "SIMULATED: no PostgreSQL, no embedding model"
    print(f"\n### Retrieval ablation, {results[0].cases_evaluated} cases ({kind})\n")
    print(format_markdown_table(results))
    print()


if __name__ == "__main__":
    main()
