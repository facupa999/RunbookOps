from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class AlertPayload(BaseModel):
    service_name: str = Field(..., min_length=1, examples=["checkout-api"])
    alert_name: str = Field(..., min_length=1, examples=["HighErrorRate503"])
    severity: Literal["sev1", "sev2", "sev3"] = "sev1"
    summary: str = Field(..., min_length=5)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RetrievedChunk(BaseModel):
    chunk_id: str
    document_slug: str
    document_title: str
    content: str
    vector_rank: int | None = None
    lexical_rank: int | None = None
    rrf_score: float = 0.0
    rerank_score: float | None = None


class DiagnosisOutput(BaseModel):
    root_cause: str
    confidence: float = Field(..., ge=0.0, le=1.0)
    citations: list[str] = Field(default_factory=list)
    evidence_summary: str


class RemediationProposal(BaseModel):
    action_type: Literal[
        "rollback_deploy", "scale_replicas", "restart_service", "purge_dlq", "none"
    ]
    service_name: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    risk_level: Literal["low", "medium", "high"]
    justification: str


class HumanDecision(BaseModel):
    approval_id: str = Field(..., description="Id of the proposal that the operator was shown.")
    decision: Literal["approved", "edited", "rejected"]
    edited_parameters: dict[str, Any] | None = None
    approver_note: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: str
    environment: str
    database: Literal["connected", "disconnected", "skipped"]
    llm_provider: str
    reranker_provider: str
