from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from backend.app.agent.graph import build_incident_graph
from backend.app.agent.state import DiagnosisAndPlanOutput
from backend.app.config import Settings, get_settings
from backend.app.llm.chat import (
    GeminiLLMProvider,
    OpenAICompatibleLLMProvider,
    _extract_json_str,
    get_llm_provider,
)
from backend.app.main import create_app
from backend.app.routers.incidents import get_incident_graph_dep
from backend.app.schemas import DiagnosisOutput, RemediationProposal, RetrievedChunk
from backend.app.security import verify_approval_token


class _StubRetriever:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def search(self, query: str, mode: str, top_k: int, service_name: str | None = None):
        self.queries.append(query)
        return [
            RetrievedChunk(
                chunk_id="ch-1",
                document_slug="rb-001-checkout-pg-pool",
                document_title="RB-001: Checkout API PostgreSQL Connection Pool Exhaustion",
                content="If a deploy occurred within 60 minutes, propose rollback_deploy.",
                rrf_score=0.032,
                rerank_score=0.95,
            )
        ]


class _StubMCPClient:
    def __init__(self, secret: str) -> None:
        self.secret = secret
        self.remediation_calls: list[dict] = []

    async def get_service_health(self, service_name: str):
        return {
            "service_name": service_name,
            "current_version": "v2.14.3",
            "replicas": 4,
            "status": "degraded",
        }

    async def list_recent_deploys(self, service_name: str, limit: int = 5):
        return [
            {
                "service_name": service_name,
                "version": "v2.14.3",
                "previous_version": "v2.14.2",
                "status": "active",
            }
        ]

    async def query_error_logs(self, service_name: str, level: str = "WARN", limit: int = 10):
        return [
            {
                "service_name": service_name,
                "level": "ERROR",
                "error_code": "ERR_PG_POOL_MAX",
                "message": "Pool exhausted",
            }
        ]

    async def execute_remediation(self, **kwargs):
        assert verify_approval_token(
            secret=self.secret,
            token=kwargs["approval_token"],
            thread_id=kwargs["thread_id"],
            service_name=kwargs["service_name"],
            action_type=kwargs["action_type"],
            parameters=kwargs["parameters"],
        )
        self.remediation_calls.append(kwargs)
        return {
            "status": "executed",
            "service_name": kwargs["service_name"],
            "action_type": kwargs["action_type"],
            "audit_log_id": "audit-123",
            "message": f"Rolled back {kwargs['service_name']} to v2.14.2.",
        }


class _SequenceLLM:
    provider_name = "stub"
    model_name = "stub-model"

    def __init__(self, responses: list[DiagnosisAndPlanOutput]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def generate_structured(self, system_prompt: str, user_prompt: str, schema):
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]

    async def generate_text(self, system_prompt: str, user_prompt: str) -> str:
        return "stub"


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    current_event = "message"
    for line in raw_text.splitlines():
        line = line.strip()
        if line.startswith("event:"):
            current_event = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            data_str = line.removeprefix("data:").strip()
            events.append((current_event, json.loads(data_str)))
    return events


def test_llm_factory_and_json_extraction():
    raw = 'Here is the JSON:\n```json\n{"a": 1, "b": "ok"}\n```'
    assert json.loads(_extract_json_str(raw)) == {"a": 1, "b": "ok"}

    g = get_llm_provider(Settings(llm_provider="gemini", gemini_api_key="test-key"))
    assert isinstance(g, GeminiLLMProvider)

    lm = get_llm_provider(Settings(llm_provider="lmstudio"))
    assert isinstance(lm, OpenAICompatibleLLMProvider)
    assert lm.provider_name == "lmstudio"


async def test_lmstudio_is_made_to_follow_the_schema(monkeypatch):
    """Asked only in the prompt, a local model answered another schema. With optional fields,
    it left out the parameters: a rollback that does not say to which version."""
    llm = get_llm_provider(Settings(llm_provider="lmstudio"))
    sent = {}

    async def create(**request):
        sent.update(request)
        answer = DiagnosisAndPlanOutput(
            diagnosis=DiagnosisOutput(root_cause="x", confidence=0.9, evidence_summary="x"),
            proposed_action=RemediationProposal(
                action_type="none", service_name="x", risk_level="low", justification="x"
            ),
        )
        message = SimpleNamespace(content=answer.model_dump_json())
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=message)])

    monkeypatch.setattr(llm._client.chat.completions, "create", create)
    await llm.generate_structured("system", "user", DiagnosisAndPlanOutput)

    enforced = sent["response_format"]["json_schema"]["schema"]
    for model in (enforced, *enforced["$defs"].values()):
        assert model["required"] == list(model["properties"])


def test_sse_triage_interrupt_and_approve_flow(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()

    secret = "test-hitl-secret"
    retriever = _StubRetriever()
    mcp_client = _StubMCPClient(secret=secret)
    llm = _SequenceLLM(
        [
            DiagnosisAndPlanOutput(
                diagnosis=DiagnosisOutput(
                    root_cause="Connection pool leak in v2.14.3",
                    confidence=0.94,
                    citations=["rb-001-checkout-pg-pool"],
                    evidence_summary="ERR_PG_POOL_MAX started right after v2.14.3 deploy.",
                ),
                proposed_action=RemediationProposal(
                    action_type="rollback_deploy",
                    service_name="checkout-api",
                    parameters={"target_version": "v2.14.2"},
                    risk_level="high",
                    justification="Matches RB-001 rollback criteria.",
                ),
            )
        ]
    )
    graph = build_incident_graph(
        retriever=retriever,
        mcp_client=mcp_client,
        llm=llm,
        approval_secret=secret,
        checkpointer=MemorySaver(),
    )

    app = create_app()
    app.dependency_overrides[get_incident_graph_dep] = lambda: graph

    with TestClient(app) as client:
        # 1. Start triage -> should pause on approval_required
        triage_resp = client.post(
            "/api/v1/incidents/triage",
            json={
                "thread_id": "thr-e2e-1",
                "alert": {
                    "service_name": "checkout-api",
                    "alert_name": "HighErrorRate503",
                    "severity": "sev1",
                    "summary": "Checkout returning 503 with ERR_PG_POOL_MAX",
                },
            },
        )
        assert triage_resp.status_code == 200
        events = _parse_sse_events(triage_resp.text)
        event_names = [name for name, _ in events]
        assert "started" in event_names
        assert "approval_required" in event_names
        assert "completed" not in event_names
        assert len(mcp_client.remediation_calls) == 0

        # 2. Check persisted state -> awaiting_approval
        state_resp = client.get("/api/v1/incidents/thr-e2e-1/state")
        assert state_resp.status_code == 200
        assert state_resp.json()["status"] == "awaiting_approval"

        # 3. Resume with human approval -> executes MCP remediation & completes
        resume_resp = client.post(
            "/api/v1/incidents/thr-e2e-1/resume",
            json={
                "approval_id": dict(events)["approval_required"]["approval_id"],
                "decision": "approved",
                "approver_note": "LGTM, rollback now",
            },
        )
        assert resume_resp.status_code == 200
        resume_events = _parse_sse_events(resume_resp.text)
        resume_names = [name for name, _ in resume_events]
        assert "completed" in resume_names
        assert len(mcp_client.remediation_calls) == 1

        final_payload = dict(resume_events)["completed"]
        assert final_payload["execution_result"]["audit_log_id"] == "audit-123"
        assert "audit-123" in final_payload["final_summary"]

    get_settings.cache_clear()


def test_hitl_rejection_skips_remediation(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()

    secret = "test-hitl-secret"
    mcp_client = _StubMCPClient(secret=secret)
    llm = _SequenceLLM(
        [
            DiagnosisAndPlanOutput(
                diagnosis=DiagnosisOutput(
                    root_cause="Pool exhaustion",
                    confidence=0.9,
                    citations=["rb-001-checkout-pg-pool"],
                    evidence_summary="ERR_PG_POOL_MAX",
                ),
                proposed_action=RemediationProposal(
                    action_type="rollback_deploy",
                    service_name="checkout-api",
                    parameters={"target_version": "v2.14.2"},
                    risk_level="high",
                    justification="Rollback",
                ),
            )
        ]
    )
    graph = build_incident_graph(
        retriever=_StubRetriever(),
        mcp_client=mcp_client,
        llm=llm,
        approval_secret=secret,
        checkpointer=MemorySaver(),
    )

    app = create_app()
    app.dependency_overrides[get_incident_graph_dep] = lambda: graph

    with TestClient(app) as client:
        triage_resp = client.post(
            "/api/v1/incidents/triage",
            json={
                "thread_id": "thr-reject-1",
                "alert": {
                    "service_name": "checkout-api",
                    "alert_name": "HighErrorRate503",
                    "severity": "sev1",
                    "summary": "Checkout 503",
                },
            },
        )
        proposal = dict(_parse_sse_events(triage_resp.text))["approval_required"]
        resume_resp = client.post(
            "/api/v1/incidents/thr-reject-1/resume",
            json={
                "approval_id": proposal["approval_id"],
                "decision": "rejected",
                "approver_note": "Investigating manually",
            },
        )
        assert resume_resp.status_code == 200
        events = dict(_parse_sse_events(resume_resp.text))
        assert "completed" in events
        assert events["completed"]["execution_result"] is None
        assert "Rejected by human operator" in events["completed"]["final_summary"]
        assert len(mcp_client.remediation_calls) == 0

    get_settings.cache_clear()


def test_readonly_and_low_confidence_retry_loop(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()

    retriever = _StubRetriever()
    mcp_client = _StubMCPClient(secret="s")
    llm = _SequenceLLM(
        [
            # Pass 1: low confidence -> triggers 1 retry retrieval
            DiagnosisAndPlanOutput(
                diagnosis=DiagnosisOutput(
                    root_cause="Uncertain latency source",
                    confidence=0.45,
                    citations=[],
                    evidence_summary="Need more context",
                ),
                proposed_action=RemediationProposal(
                    action_type="none",
                    service_name="checkout-api",
                    risk_level="low",
                    justification="Need more info",
                ),
                refined_search_query="UPSTREAM_STRIPE_SLOW_RESPONSE checkout-api",
            ),
            # Pass 2: high confidence read-only -> finishes without HITL interrupt
            DiagnosisAndPlanOutput(
                diagnosis=DiagnosisOutput(
                    root_cause="Upstream Stripe gateway latency",
                    confidence=0.91,
                    citations=["rb-007-checkout-payment-timeout"],
                    evidence_summary="UPSTREAM_STRIPE_SLOW_RESPONSE with no recent deploy.",
                ),
                proposed_action=RemediationProposal(
                    action_type="none",
                    service_name="checkout-api",
                    risk_level="low",
                    justification="External outage, read-only escalation per RB-007.",
                ),
            ),
        ]
    )
    graph = build_incident_graph(
        retriever=retriever,
        mcp_client=mcp_client,
        llm=llm,
        approval_secret="s",
        checkpointer=MemorySaver(),
    )

    app = create_app()
    app.dependency_overrides[get_incident_graph_dep] = lambda: graph

    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/incidents/triage",
            json={
                "thread_id": "thr-readonly-1",
                "alert": {
                    "service_name": "checkout-api",
                    "alert_name": "CheckoutLatencyP95Elevated",
                    "severity": "sev2",
                    "summary": "Latency elevated to 3200ms",
                },
            },
        )
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        names = [n for n, _ in events]
        assert "approval_required" not in names
        assert "completed" in names
        assert len(retriever.queries) == 2
        assert retriever.queries[1] == "UPSTREAM_STRIPE_SLOW_RESPONSE checkout-api"
        assert llm.calls == 2

    get_settings.cache_clear()
