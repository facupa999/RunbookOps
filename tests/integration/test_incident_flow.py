"""Alert -> diagnosis -> approval -> remediation -> audit, over the real API, MCP server and DB.

Only the LLM and the embeddings are stubbed, so the flow is deterministic and needs no API key.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.app.agent.state import DiagnosisAndPlanOutput
from backend.app.config import get_settings
from backend.app.main import create_app
from backend.app.mcp_client import RunbookOpsMCPClient
from backend.app.routers import incidents
from backend.app.routers.rag import get_embedder_dep
from backend.app.schemas import DiagnosisOutput, RemediationProposal
from evals.run_ablation import _dense_trigram_vector

ALERT = {
    "service_name": "checkout-api",
    "alert_name": "HighErrorRate503",
    "severity": "sev1",
    "summary": "Checkout returning 503 with ERR_PG_POOL_MAX after recent deploy",
}


class HashEmbedder:
    dim = 768

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [_dense_trigram_vector(text, dim=self.dim) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        return _dense_trigram_vector(text, dim=self.dim)


class RollbackLLM:
    provider_name = "stub"
    model_name = "stub"

    async def generate_structured(self, system_prompt: str, user_prompt: str, schema):
        assert "v2.14.3" in user_prompt, "live MCP telemetry must reach the prompt"
        return DiagnosisAndPlanOutput(
            diagnosis=DiagnosisOutput(
                root_cause="Connection pool leak in v2.14.3",
                confidence=0.94,
                citations=["rb-001-checkout-pg-pool"],
                evidence_summary="ERR_PG_POOL_MAX started right after the v2.14.3 deploy.",
            ),
            proposed_action=RemediationProposal(
                action_type="rollback_deploy",
                service_name="checkout-api",
                parameters={"target_version": "v2.14.2"},
                risk_level="high",
                justification="Matches RB-001 rollback criteria.",
            ),
        )


class Incident:
    """One API deployment plus a record of what the backend sent to the MCP server."""

    def __init__(self, database_url: str, mcp_url: str) -> None:
        self.database_url = database_url
        self.mcp_url = mcp_url
        self.remediation_calls: list[dict] = []

    @contextmanager
    def api(self):
        """Start a fresh API process state: new pools, new checkpointer, new graph."""
        get_settings.cache_clear()
        app = create_app()
        app.dependency_overrides[get_embedder_dep] = HashEmbedder
        options = {"loop_factory": asyncio.SelectorEventLoop}
        with TestClient(app, backend_options=options) as client:
            yield client
        get_settings.cache_clear()

    def execute(self, **overrides):
        """Call the MCP server directly with the approved call, changing only `overrides`."""
        call = {**self.remediation_calls[0], **overrides}
        return asyncio.run(RunbookOpsMCPClient(self.mcp_url).execute_remediation(**call))

    def query(self, sql: str) -> list[tuple]:
        with psycopg.connect(self.database_url) as conn:
            return conn.execute(sql).fetchall()

    def version(self) -> str:
        return self.query("SELECT current_version FROM services WHERE name = 'checkout-api'")[0][0]

    def audit_rows(self) -> list[tuple]:
        return self.query("SELECT decision, parameters, approver_note FROM remediation_audit_log")


@pytest.fixture
def incident(database_url: str, mcp_url: str, monkeypatch: pytest.MonkeyPatch) -> Incident:
    monkeypatch.setenv("MCP_SERVER_URL", mcp_url)
    monkeypatch.setenv("RERANKER_PROVIDER", "none")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setattr(incidents, "get_llm_provider", lambda settings: RollbackLLM())
    result = Incident(database_url, mcp_url)

    class RecordingMCPClient(RunbookOpsMCPClient):
        async def execute_remediation(self, **kwargs):
            result.remediation_calls.append(kwargs)
            return await super().execute_remediation(**kwargs)

    monkeypatch.setattr(incidents, "RunbookOpsMCPClient", RecordingMCPClient)
    return result


def sse_events(response) -> dict[str, dict]:
    assert response.status_code == 200, response.text
    events, name = {}, "message"
    for line in response.text.splitlines():
        if line.startswith("event:"):
            name = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            events[name] = json.loads(line.removeprefix("data:"))
    return events


def triage(client: TestClient) -> str:
    assert client.post("/api/v1/documents/ingest").json()["documents_ingested"] == 15
    events = sse_events(client.post("/api/v1/incidents/triage", json={"alert": ALERT}))
    assert "approval_required" in events, events
    return events["started"]["thread_id"]


def decide(client: TestClient, thread_id: str, **decision) -> dict[str, dict]:
    return sse_events(client.post(f"/api/v1/incidents/{thread_id}/resume", json=decision))


def test_approval_survives_an_api_restart_and_is_audited(incident: Incident):
    with incident.api() as client:
        thread_id = triage(client)
        assert incident.version() == "v2.14.3"
        assert incident.audit_rows() == []

    with incident.api() as client:
        state = client.get(f"/api/v1/incidents/{thread_id}/state")
        assert state.status_code == 200, state.text
        assert state.json()["status"] == "awaiting_approval"
        events = decide(client, thread_id, decision="approved", approver_note="pool leak")

    assert events["completed"]["execution_result"]["status"] == "executed"
    assert incident.version() == "v2.14.2"
    assert incident.audit_rows() == [("approved", {"target_version": "v2.14.2"}, "pool leak")]


def test_rejection_changes_nothing(incident: Incident):
    with incident.api() as client:
        events = decide(client, triage(client), decision="rejected")

    assert events["completed"]["execution_result"] is None
    assert incident.version() == "v2.14.3"
    assert incident.audit_rows() == []


def test_reused_thread_does_not_report_the_previous_remediation(incident: Incident):
    """A rejected proposal must not be reported as executed because an older one was."""
    with incident.api() as client:
        thread_id = triage(client)
        decide(client, thread_id, decision="approved")
        same_thread = {"alert": ALERT, "thread_id": thread_id}
        client.post("/api/v1/incidents/triage", json=same_thread)
        events = decide(client, thread_id, decision="rejected")

    assert "Rejected by human operator" in events["completed"]["final_summary"]
    assert events["completed"]["execution_result"] is None


def test_edited_parameters_are_what_gets_executed(incident: Incident):
    with incident.api() as client:
        edited = {"target_version": "v2.14.1"}
        decide(client, triage(client), decision="edited", edited_parameters=edited)

    assert incident.version() == "v2.14.1"
    assert incident.audit_rows() == [("edited", edited, None)]


def test_token_does_not_authorize_other_parameters(incident: Incident, monkeypatch):
    """An approval for v2.14.2 must not be usable to deploy any other version."""

    async def keep_token_unused(self, **kwargs):
        incident.remediation_calls.append(kwargs)
        return {"status": "executed"}

    monkeypatch.setattr(incidents.RunbookOpsMCPClient, "execute_remediation", keep_token_unused)
    with incident.api() as client:
        decide(client, triage(client), decision="approved")

    with pytest.raises(RuntimeError, match="approval_token"):
        incident.execute(parameters={"target_version": "v0.0.1"})
    assert incident.version() == "v2.14.3"

    incident.execute()
    assert incident.version() == "v2.14.2"


def test_token_is_single_use(incident: Incident):
    with incident.api() as client:
        decide(client, triage(client), decision="approved")

    with pytest.raises(RuntimeError, match="approval_token"):
        incident.execute()
    assert len(incident.audit_rows()) == 1


def test_concurrent_replays_execute_once(incident: Incident, monkeypatch):
    async def keep_token_unused(self, **kwargs):
        incident.remediation_calls.append(kwargs)
        return {"status": "executed"}

    monkeypatch.setattr(incidents.RunbookOpsMCPClient, "execute_remediation", keep_token_unused)
    with incident.api() as client:
        decide(client, triage(client), decision="approved")

    async def replay_together():
        mcp = RunbookOpsMCPClient(incident.mcp_url)
        calls = [mcp.execute_remediation(**incident.remediation_calls[0]) for _ in range(5)]
        return await asyncio.gather(*calls, return_exceptions=True)

    results = asyncio.run(replay_together())
    assert sum(isinstance(r, dict) for r in results) == 1, results
    assert len(incident.audit_rows()) == 1


def test_approving_twice_at_once_executes_once(incident: Incident):
    """A double click, or two operators, must not turn one proposal into two remediations."""
    with incident.api() as client, ThreadPoolExecutor(2) as pool:
        thread_id = triage(client)
        list(pool.map(lambda _: decide(client, thread_id, decision="approved"), range(2)))

    assert len(incident.audit_rows()) == 1


def test_rejecting_after_a_failed_execution_does_not_execute(incident: Incident, monkeypatch):
    real_execute = incidents.RunbookOpsMCPClient.execute_remediation

    async def mcp_is_down(self, **kwargs):
        raise ConnectionError("MCP server unreachable")

    with incident.api() as client:
        thread_id = triage(client)
        monkeypatch.setattr(incidents.RunbookOpsMCPClient, "execute_remediation", mcp_is_down)
        assert "error" in decide(client, thread_id, decision="approved")
        monkeypatch.setattr(incidents.RunbookOpsMCPClient, "execute_remediation", real_execute)
        late = client.post(f"/api/v1/incidents/{thread_id}/resume", json={"decision": "rejected"})
        assert late.status_code == 409

    assert incident.version() == "v2.14.3"
    assert incident.audit_rows() == []


def test_refused_remediation_leaves_no_trace_and_says_why(incident: Incident):
    with incident.api() as client:
        edited = {"target_version": ""}
        events = decide(client, triage(client), decision="edited", edited_parameters=edited)

    assert "requires 'target_version'" in events["error"]["detail"]
    assert incident.version() == "v2.14.3"
    assert incident.audit_rows() == []
    assert incident.query("SELECT * FROM used_approvals") == []
