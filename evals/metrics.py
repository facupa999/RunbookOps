from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.llm.chat import LLMProvider


class GoldenCase(BaseModel):
    id: str
    category: Literal["lexical", "semantic", "agentic"]
    service_name: str
    query: str
    expected_doc_slugs: list[str]
    expected_tools: list[str] = Field(default_factory=list)
    expected_action_type: str | None = None
    expect_hitl_interrupt: bool | None = None


class FaithfulnessVerdict(BaseModel):
    score: float = Field(..., ge=0.0, le=1.0)
    supported_claims: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    reasoning: str


def load_golden_dataset(
    path: Path | str = Path("evals/dataset/golden_incidents.jsonl"),
) -> list[GoldenCase]:
    file_path = Path(path)
    cases: list[GoldenCase] = []
    for line in file_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        cases.append(GoldenCase.model_validate(json.loads(line)))
    return cases


def context_recall_at_k(
    retrieved_slugs: list[str], expected_slugs: list[str], k: int = 5
) -> float:
    """Fraction of expected document slugs found in the top-k unique retrieved slugs."""
    if not expected_slugs:
        return 1.0
    top_unique = list(dict.fromkeys(retrieved_slugs))[:k]
    hits = sum(1 for slug in expected_slugs if slug in top_unique)
    return hits / len(expected_slugs)


def reciprocal_rank_at_k(
    retrieved_slugs: list[str], expected_slugs: list[str], k: int = 5
) -> float:
    """Reciprocal rank (1/rank) of the first relevant document slug in top-k."""
    if not expected_slugs:
        return 1.0
    expected_set = set(expected_slugs)
    top_unique = list(dict.fromkeys(retrieved_slugs))[:k]
    for rank, slug in enumerate(top_unique, start=1):
        if slug in expected_set:
            return 1.0 / rank
    return 0.0


def tool_call_accuracy(actual_tool_names: list[str], expected_tools: list[str]) -> float:
    """Fraction of expected MCP tools actually invoked by the agent."""
    if not expected_tools:
        return 1.0
    actual_set = set(actual_tool_names)
    hits = sum(1 for t in expected_tools if t in actual_set)
    return hits / len(expected_tools)


def hitl_gate_accuracy(actual_interrupted: bool, expected_interrupt: bool) -> float:
    return 1.0 if actual_interrupted == expected_interrupt else 0.0


def lexical_faithfulness_score(diagnosis_text: str, context_texts: list[str]) -> float:
    """Fast deterministic faithfulness proxy checking token grounding against retrieved context."""
    tokens = [t for t in re.findall(r"[A-Za-z0-9_\-\.]{4,}", diagnosis_text.lower())]
    if not tokens:
        return 0.0
    corpus = " ".join(context_texts).lower()
    supported = sum(1 for tok in set(tokens) if tok in corpus)
    return round(supported / len(set(tokens)), 4)


FAITHFULNESS_JUDGE_PROMPT = """You are a strict AI Systems Evaluator grading Faithfulness.
Given the retrieved runbook/telemetry context and the agent's diagnosis, verify whether every
factual claim (error codes, versions, root cause, remediation policy) is strictly supported by
the context. Penalize any hallucinated or unsupported claim.
Return a score between 0.0 (completely unfaithful) and 1.0 (100% grounded)."""


async def evaluate_faithfulness_llm(
    llm: LLMProvider,
    diagnosis_text: str,
    context_texts: list[str],
) -> FaithfulnessVerdict:
    joined_context = "\n\n---\n\n".join(context_texts)
    user_prompt = (
        f"### Retrieved Context\n{joined_context}\n\n"
        f"### Agent Diagnosis\n{diagnosis_text}"
    )
    return await llm.generate_structured(
        system_prompt=FAITHFULNESS_JUDGE_PROMPT,
        user_prompt=user_prompt,
        schema=FaithfulnessVerdict,
    )
