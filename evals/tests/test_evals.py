from __future__ import annotations

from collections import Counter

from backend.app.rag.corpus import load_corpus
from evals.metrics import (
    FaithfulnessVerdict,
    context_recall_at_k,
    evaluate_faithfulness_llm,
    hitl_gate_accuracy,
    lexical_faithfulness_score,
    load_golden_dataset,
    reciprocal_rank_at_k,
    tool_call_accuracy,
)
from evals.run_ablation import OfflineHybridRetriever, evaluate_mode, format_markdown_table


def test_golden_dataset_integrity_and_balance():
    cases = load_golden_dataset()
    assert len(cases) == 60

    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids))

    counts = Counter(c.category for c in cases)
    assert counts == {"lexical": 20, "semantic": 20, "agentic": 20}

    valid_slugs = {doc.slug for doc in load_corpus("data/corpus")}
    for case in cases:
        assert case.expected_doc_slugs, f"Missing expected_doc_slugs for {case.id}"
        for slug in case.expected_doc_slugs:
            assert slug in valid_slugs, f"Unknown slug '{slug}' in case {case.id}"

    agentic_cases = [c for c in cases if c.category == "agentic"]
    assert any(c.expect_hitl_interrupt is True for c in agentic_cases)
    assert any(c.expect_hitl_interrupt is False for c in agentic_cases)
    for case in agentic_cases:
        assert len(case.expected_tools) >= 3
        assert case.expected_action_type is not None


def test_deterministic_metrics_math():
    assert context_recall_at_k(["a", "b", "c"], ["b", "d"], k=3) == 0.5
    assert reciprocal_rank_at_k(["x", "b", "a"], ["a", "b"], k=3) == 0.5
    assert tool_call_accuracy(
        ["get_service_health", "list_recent_deploys", "query_error_logs"],
        ["get_service_health", "list_recent_deploys", "query_error_logs"],
    ) == 1.0
    assert hitl_gate_accuracy(True, True) == 1.0
    assert hitl_gate_accuracy(False, True) == 0.0

    faith = lexical_faithfulness_score(
        "ERR_PG_POOL_MAX occurred on checkout-api after deploy",
        ["Alert ERR_PG_POOL_MAX on checkout-api right after deploy v2.14.3"],
    )
    assert faith >= 0.8


class _StubJudgeLLM:
    provider_name = "stub"
    model_name = "stub-judge"

    async def generate_structured(self, system_prompt: str, user_prompt: str, schema):
        return FaithfulnessVerdict(
            score=0.95,
            supported_claims=["ERR_PG_POOL_MAX linked to v2.14.3"],
            unsupported_claims=[],
            reasoning="All claims are grounded in retrieved context.",
        )

    async def generate_text(self, system_prompt: str, user_prompt: str) -> str:
        return "ok"


async def test_llm_as_a_judge_faithfulness():
    verdict = await evaluate_faithfulness_llm(
        llm=_StubJudgeLLM(),
        diagnosis_text="Connection pool exhausted (ERR_PG_POOL_MAX) after v2.14.3 deploy.",
        context_texts=["RB-001: ERR_PG_POOL_MAX after recent deploy v2.14.3."],
    )
    assert verdict.score >= 0.9
    assert len(verdict.unsupported_claims) == 0


async def test_eval_quality_gate_hybrid_beats_vector_baseline():
    cases = load_golden_dataset()
    retriever = OfflineHybridRetriever()

    vector_metrics = await evaluate_mode(retriever, cases, mode="vector", top_k=5)
    hybrid_metrics = await evaluate_mode(retriever, cases, mode="hybrid", top_k=5)

    assert hybrid_metrics.context_recall_at_5 >= 0.85
    assert hybrid_metrics.context_recall_at_5 >= vector_metrics.context_recall_at_5
    assert hybrid_metrics.mrr_at_5 >= vector_metrics.mrr_at_5

    table = format_markdown_table([vector_metrics, hybrid_metrics])
    assert "Baseline (Vector-Only)" in table
    assert "Hybrid Search (RRF)" in table
