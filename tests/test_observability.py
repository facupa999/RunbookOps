from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from backend.app.agent.graph import build_incident_graph
from backend.app.agent.state import DiagnosisAndPlanOutput
from backend.app.config import Settings
from backend.app.llm.chat import LLMUsage, estimate_cost_usd
from backend.app.observability import NoOpTracer, get_tracer
from backend.app.schemas import DiagnosisOutput, RemediationProposal, RetrievedChunk


class _SpyTracer:
    enabled = True

    def __init__(self) -> None:
        self.traces: list[dict] = []
        self.spans: list[dict] = []
        self.generations: list[dict] = []
        self.flushes = 0

    def get_trace_url(self, trace_id: str) -> str:
        return f"http://localhost:3001/trace/{trace_id}"

    def start_trace(self, trace_id: str, name: str, input_data, metadata=None) -> str:
        self.traces.append({"trace_id": trace_id, "name": name, "metadata": metadata})
        return self.get_trace_url(trace_id)

    def record_span(
        self, trace_id: str, name: str, input_data, output_data, latency_ms: float, metadata=None
    ) -> None:
        self.spans.append({"trace_id": trace_id, "name": name, "latency_ms": latency_ms})

    def record_generation(
        self, trace_id: str, name: str, model: str, input_data, output_data, usage=None
    ) -> None:
        self.generations.append(
            {"trace_id": trace_id, "name": name, "model": model, "usage": usage}
        )

    def flush(self) -> None:
        self.flushes += 1


class _StubRetriever:
    async def search(self, query: str, mode: str, top_k: int, service_name: str | None = None):
        return [
            RetrievedChunk(
                chunk_id="c1",
                document_slug="rb-001-checkout-pg-pool",
                document_title="RB-001",
                content="Rollback on recent deploy.",
                rrf_score=0.03,
                rerank_score=0.92,
            )
        ]


class _StubMCP:
    async def get_service_health(self, service_name: str):
        return {"service_name": service_name, "status": "degraded"}

    async def list_recent_deploys(self, service_name: str, limit: int = 5):
        return [{"version": "v2.14.3", "previous_version": "v2.14.2"}]

    async def query_error_logs(self, service_name: str, level: str = "WARN", limit: int = 10):
        return [{"error_code": "ERR_PG_POOL_MAX"}]

    async def execute_remediation(self, **kwargs):
        return {"status": "executed", "audit_log_id": "aud-99", "message": "Rolled back"}


class _UsageLLM:
    provider_name = "gemini"
    model_name = "gemini-2.5-flash"

    def __init__(self) -> None:
        self.last_usage: LLMUsage | None = None

    async def generate_structured(self, system_prompt: str, user_prompt: str, schema):
        self.last_usage = LLMUsage(
            provider="gemini",
            model="gemini-2.5-flash",
            input_tokens=1200,
            output_tokens=250,
            total_tokens=1450,
            latency_ms=340.5,
            estimated_cost_usd=estimate_cost_usd("gemini", "gemini-2.5-flash", 1200, 250),
        )
        return DiagnosisAndPlanOutput(
            diagnosis=DiagnosisOutput(
                root_cause="Pool leak in v2.14.3",
                confidence=0.95,
                citations=["rb-001-checkout-pg-pool"],
                evidence_summary="ERR_PG_POOL_MAX",
            ),
            proposed_action=RemediationProposal(
                action_type="rollback_deploy",
                service_name="checkout-api",
                parameters={"target_version": "v2.14.2"},
                risk_level="high",
                justification="RB-001",
            ),
        )

    async def generate_text(self, system_prompt: str, user_prompt: str) -> str:
        return "ok"


def test_cost_estimation_cloud_vs_lmstudio():
    gemini_cost = estimate_cost_usd("gemini", "gemini-2.5-flash", 1_000_000, 1_000_000)
    assert gemini_cost == 0.75
    lmstudio_cost = estimate_cost_usd("lmstudio", "local-model", 500_000, 500_000)
    assert lmstudio_cost == 0.0


def test_get_tracer_returns_noop_when_disabled():
    tracer = get_tracer(Settings(app_env="test", langfuse_enabled=True))
    assert isinstance(tracer, NoOpTracer)


async def test_graph_emits_full_langfuse_trace_and_metrics():
    spy = _SpyTracer()
    graph = build_incident_graph(
        retriever=_StubRetriever(),
        mcp_client=_StubMCP(),
        llm=_UsageLLM(),
        approval_secret="sec",
        checkpointer=MemorySaver(),
        tracer=spy,
    )
    config = {"configurable": {"thread_id": "thr-obs-1"}}
    initial = {
        "thread_id": "thr-obs-1",
        "alert": {
            "service_name": "checkout-api",
            "alert_name": "HighErrorRate503",
            "severity": "sev1",
            "summary": "503 spike",
        },
        "retry_count": 0,
        "needs_retry": False,
        "tool_calls": [],
        "events": [],
    }

    await graph.ainvoke(initial, config=config)
    await graph.ainvoke(Command(resume={"decision": "approved"}), config=config)
    snapshot = await graph.aget_state(config)
    values = snapshot.values

    assert values["trace_url"] == "http://localhost:3001/trace/thr-obs-1"
    assert values["metrics"]["total_tokens"] == 1450
    assert values["metrics"]["estimated_cost_usd"] > 0
    assert len(spy.traces) == 1
    assert len(spy.generations) == 1
    span_names = {s["name"] for s in spy.spans}
    assert {
        "hybrid_retrieve",
        "mcp_investigate",
        "human_approval_gate",
        "execute_remediation",
    }.issubset(span_names)
    assert spy.flushes >= 2
