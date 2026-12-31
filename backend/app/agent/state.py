from __future__ import annotations

from typing import Any, TypedDict

from pydantic import BaseModel, Field

from backend.app.schemas import DiagnosisOutput, RemediationProposal


class DiagnosisAndPlanOutput(BaseModel):
    diagnosis: DiagnosisOutput
    proposed_action: RemediationProposal
    refined_search_query: str | None = Field(
        default=None,
        description="Optional refined query if confidence < 0.6 and another retrieval pass helps.",
    )


class IncidentState(TypedDict, total=False):
    thread_id: str
    alert: dict[str, Any]
    search_queries: list[str]
    retrieved_chunks: list[dict[str, Any]]
    mcp_telemetry: dict[str, Any]
    diagnosis: dict[str, Any] | None
    proposed_action: dict[str, Any] | None
    approval_id: str
    human_decision: dict[str, Any] | None
    execution_result: dict[str, Any] | None
    final_summary: str | None
    retry_count: int
    needs_retry: bool
    tool_calls: list[dict[str, Any]]
    events: list[str]
    trace_url: str | None
    metrics: dict[str, Any]
