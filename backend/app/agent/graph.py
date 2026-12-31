from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from backend.app.agent.state import DiagnosisAndPlanOutput, IncidentState
from backend.app.llm.chat import LLMProvider
from backend.app.observability import NoOpTracer, ObservabilityTracer
from backend.app.security import mint_approval_token

logger = logging.getLogger(__name__)

DIAGNOSIS_SYSTEM_PROMPT = """You are RunbookOps, a senior Site Reliability Engineer (SRE) agent.
Analyze the incoming production alert using ONLY the retrieved runbooks/postmortems and live MCP
telemetry provided.

Rules:
1. Ground every root cause claim in the retrieved runbook slugs and live telemetry.
2. Cite document slugs (e.g., "rb-001-checkout-pg-pool", "pm-001-checkout-v211-pool-leak") in
   `diagnosis.citations`.
3. Follow the remediation policies strictly:
   - If a deploy happened recently and logs match a known regression, propose `rollback_deploy`
     with `target_version` equal to `previous_version` (risk_level="high").
   - If logs show `KID_NOT_FOUND_IN_KEYSET` or `JWT_JWKS_STALE_KEY` with no recent deploy,
     propose `restart_service` with `{"rolling": true}` (risk_level="medium").
   - If logs show `SCHEMA_VALIDATION_DLQ` poison pills, propose `purge_dlq` with
     `{"queue_name": "payments-events-dlq", "archive_to_s3": true}` (risk_level="high").
   - If the issue is an external third-party outage or read-only escalation, propose
     `action_type="none"` (risk_level="low").
4. Never fabricate error codes, deploy versions, or runbook slugs not present in the context.
"""


async def _call_with_retry(fn, *args, retries: int = 2, delay_s: float = 0.25, **kwargs):
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(delay_s * (attempt + 1))
    raise last_exc  # type: ignore[misc]


def build_incident_graph(
    *,
    retriever: Any,
    mcp_client: Any,
    llm: LLMProvider,
    approval_secret: str,
    checkpointer: Any,
    search_mode: str = "hybrid_rerank",
    tracer: ObservabilityTracer | None = None,
):
    """Build and compile the RunbookOps LangGraph StateGraph with HITL interrupt."""
    obs: ObservabilityTracer = tracer or NoOpTracer()

    def _merge_metrics(
        state: IncidentState,
        node_name: str,
        latency_ms: float,
        usage: Any = None,
    ) -> dict[str, Any]:
        metrics = dict(state.get("metrics") or {})
        node_lat = dict(metrics.get("node_latencies_ms") or {})
        node_lat[node_name] = round(node_lat.get(node_name, 0.0) + latency_ms, 2)
        metrics["node_latencies_ms"] = node_lat
        metrics["total_latency_ms"] = round(sum(node_lat.values()), 2)
        if usage is not None:
            metrics["input_tokens"] = metrics.get("input_tokens", 0) + usage.input_tokens
            metrics["output_tokens"] = metrics.get("output_tokens", 0) + usage.output_tokens
            metrics["total_tokens"] = metrics.get("total_tokens", 0) + usage.total_tokens
            metrics["estimated_cost_usd"] = round(
                metrics.get("estimated_cost_usd", 0.0) + usage.estimated_cost_usd, 6
            )
            metrics["llm_provider"] = usage.provider
            metrics["llm_model"] = usage.model
        return metrics

    async def triage_alert(state: IncidentState) -> dict[str, Any]:
        start = time.perf_counter()
        alert = state["alert"]
        service = alert["service_name"]
        trace_url = obs.start_trace(
            trace_id=state["thread_id"],
            name="incident_triage",
            input_data=alert,
            metadata={
                "service_name": service,
                "alert_name": alert["alert_name"],
                "severity": alert["severity"],
                "search_mode": search_mode,
                "llm_provider": getattr(llm, "provider_name", "unknown"),
                "llm_model": getattr(llm, "model_name", "unknown"),
            },
        )
        query = f"{service} {alert['alert_name']} {alert['summary']}"
        events = list(state.get("events", []))
        events.append(
            f"Triaged {alert['severity'].upper()} alert on {service}: {alert['alert_name']}"
        )
        elapsed_ms = (time.perf_counter() - start) * 1000
        return {
            "search_queries": [query],
            "retry_count": state.get("retry_count", 0),
            "tool_calls": list(state.get("tool_calls", [])),
            "events": events,
            "trace_url": trace_url,
            "metrics": _merge_metrics(state, "triage_alert", elapsed_ms),
        }

    async def hybrid_retrieve(state: IncidentState) -> dict[str, Any]:
        start = time.perf_counter()
        alert = state["alert"]
        service = alert["service_name"]
        queries = state.get("search_queries", [])
        active_query = queries[-1] if queries else f"{service} {alert['summary']}"

        chunks = await retriever.search(
            query=active_query,
            mode=search_mode,
            top_k=5,
            service_name=service,
        )
        serialized = [c.model_dump() if hasattr(c, "model_dump") else dict(c) for c in chunks]
        events = list(state.get("events", []))
        slugs = list(dict.fromkeys(c["document_slug"] for c in serialized))
        events.append(f"Retrieved {len(serialized)} chunks ({search_mode}) from {slugs}")
        elapsed_ms = (time.perf_counter() - start) * 1000
        obs.record_span(
            trace_id=state["thread_id"],
            name="hybrid_retrieve",
            input_data={"query": active_query, "mode": search_mode, "service_name": service},
            output_data={"chunks_count": len(serialized), "slugs": slugs},
            latency_ms=elapsed_ms,
        )
        return {
            "retrieved_chunks": serialized,
            "needs_retry": False,
            "events": events,
            "metrics": _merge_metrics(state, "hybrid_retrieve", elapsed_ms),
        }

    async def mcp_investigate(state: IncidentState) -> dict[str, Any]:
        start = time.perf_counter()
        service = state["alert"]["service_name"]
        tool_calls = list(state.get("tool_calls", []))
        telemetry: dict[str, Any] = {}

        # 1. Service Health
        try:
            health = await _call_with_retry(mcp_client.get_service_health, service)
            telemetry["health"] = health
            tool_calls.append(
                {"tool": "get_service_health", "args": {"service_name": service}, "ok": True}
            )
        except Exception as exc:
            telemetry["health_error"] = str(exc)
            tool_calls.append(
                {"tool": "get_service_health", "args": {"service_name": service}, "ok": False}
            )

        # 2. Recent Deploys
        try:
            deploys = await _call_with_retry(mcp_client.list_recent_deploys, service, limit=5)
            telemetry["recent_deploys"] = deploys
            tool_calls.append(
                {
                    "tool": "list_recent_deploys",
                    "args": {"service_name": service, "limit": 5},
                    "ok": True,
                }
            )
        except Exception as exc:
            telemetry["deploys_error"] = str(exc)
            tool_calls.append(
                {
                    "tool": "list_recent_deploys",
                    "args": {"service_name": service, "limit": 5},
                    "ok": False,
                }
            )

        # 3. Error Logs
        try:
            logs = await _call_with_retry(
                mcp_client.query_error_logs, service, level="WARN", limit=10
            )
            telemetry["error_logs"] = logs
            tool_calls.append(
                {
                    "tool": "query_error_logs",
                    "args": {"service_name": service, "level": "WARN", "limit": 10},
                    "ok": True,
                }
            )
        except Exception as exc:
            telemetry["logs_error"] = str(exc)
            tool_calls.append(
                {
                    "tool": "query_error_logs",
                    "args": {"service_name": service, "level": "WARN", "limit": 10},
                    "ok": False,
                }
            )

        events = list(state.get("events", []))
        events.append(
            f"Collected MCP telemetry for {service}: "
            f"{len(telemetry.get('recent_deploys', []))} deploys, "
            f"{len(telemetry.get('error_logs', []))} logs"
        )
        elapsed_ms = (time.perf_counter() - start) * 1000
        obs.record_span(
            trace_id=state["thread_id"],
            name="mcp_investigate",
            input_data={"service_name": service},
            output_data={
                "deploys_count": len(telemetry.get("recent_deploys", [])),
                "logs_count": len(telemetry.get("error_logs", [])),
            },
            latency_ms=elapsed_ms,
        )
        return {
            "mcp_telemetry": telemetry,
            "tool_calls": tool_calls,
            "events": events,
            "metrics": _merge_metrics(state, "mcp_investigate", elapsed_ms),
        }

    async def diagnose_and_plan(state: IncidentState) -> dict[str, Any]:
        start = time.perf_counter()
        chunks = state.get("retrieved_chunks", [])
        context_block = "\n\n---\n\n".join(
            f"[{c['document_slug']}] {c['document_title']}\n{c['content']}" for c in chunks
        )
        user_prompt = (
            f"### Incoming Alert\n{json.dumps(state['alert'], indent=2)}\n\n"
            f"### Live MCP Telemetry\n{json.dumps(state.get('mcp_telemetry', {}), indent=2)}\n\n"
            f"### Retrieved Runbooks & Postmortems\n{context_block or 'No chunks retrieved.'}"
        )

        output = await llm.generate_structured(
            system_prompt=DIAGNOSIS_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=DiagnosisAndPlanOutput,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000
        usage = getattr(llm, "last_usage", None)
        obs.record_generation(
            trace_id=state["thread_id"],
            name="diagnose_and_plan",
            model=getattr(llm, "model_name", "unknown"),
            input_data={"alert": state["alert"], "chunks_count": len(chunks)},
            output_data=output.model_dump(),
            usage=usage,
        )

        queries = list(state.get("search_queries", []))
        retry_count = state.get("retry_count", 0)
        needs_retry = False
        if output.diagnosis.confidence < 0.6 and retry_count < 1:
            retry_count += 1
            needs_retry = True
            refined = (
                output.refined_search_query
                or f"{state['alert']['service_name']} {output.diagnosis.root_cause}"
            )
            queries.append(refined)

        events = list(state.get("events", []))
        events.append(
            f"Diagnosed root cause (confidence={output.diagnosis.confidence:.2f}); "
            f"proposed={output.proposed_action.action_type} "
            f"(risk={output.proposed_action.risk_level})"
        )
        return {
            "diagnosis": output.diagnosis.model_dump(),
            "proposed_action": output.proposed_action.model_dump(),
            # Saved before the human decides, so every resume of this proposal shares one id.
            "approval_id": uuid.uuid4().hex,
            "search_queries": queries,
            "retry_count": retry_count,
            "needs_retry": needs_retry,
            "events": events,
            "metrics": _merge_metrics(state, "diagnose_and_plan", elapsed_ms, usage=usage),
        }

    def route_after_diagnosis(
        state: IncidentState,
    ) -> Literal["hybrid_retrieve", "human_approval_gate", "final_report"]:
        if state.get("needs_retry"):
            return "hybrid_retrieve"

        proposed = state.get("proposed_action") or {}
        action_type = proposed.get("action_type", "none")
        risk_level = proposed.get("risk_level", "low")
        if action_type != "none" and risk_level in ("medium", "high"):
            return "human_approval_gate"
        return "final_report"

    async def human_approval_gate(state: IncidentState) -> dict[str, Any]:
        """Pause execution via LangGraph interrupt() until a human approves, edits, or rejects."""
        obs.flush()
        decision_payload = interrupt(
            {
                "type": "approval_required",
                "thread_id": state["thread_id"],
                "approval_id": state["approval_id"],
                "trace_url": state.get("trace_url"),
                "metrics": state.get("metrics"),
                "diagnosis": state.get("diagnosis"),
                "proposed_action": state.get("proposed_action"),
            }
        )
        events = list(state.get("events", []))
        decision_str = (
            decision_payload.get("decision", "rejected")
            if isinstance(decision_payload, dict)
            else "rejected"
        )
        obs.record_span(
            trace_id=state["thread_id"],
            name="human_approval_gate",
            input_data={"proposed_action": state.get("proposed_action")},
            output_data={"decision": decision_payload},
            latency_ms=0.0,
        )
        events.append(f"Human operator decision recorded: {decision_str}")
        return {
            "human_decision": decision_payload,
            "events": events,
        }

    def route_after_approval(
        state: IncidentState,
    ) -> Literal["execute_remediation", "final_report"]:
        decision = (state.get("human_decision") or {}).get("decision", "rejected")
        if decision in ("approved", "edited"):
            return "execute_remediation"
        return "final_report"

    async def execute_remediation(state: IncidentState) -> dict[str, Any]:
        start = time.perf_counter()
        proposed = state.get("proposed_action") or {}
        human = state.get("human_decision") or {}
        decision = human.get("decision", "approved")
        service = proposed["service_name"]
        action_type = proposed["action_type"]
        parameters = dict(proposed.get("parameters", {}))
        if decision == "edited" and human.get("edited_parameters"):
            parameters.update(human["edited_parameters"])

        token = mint_approval_token(
            secret=approval_secret,
            approval_id=state["approval_id"],
            thread_id=state["thread_id"],
            service_name=service,
            action_type=action_type,
            parameters=parameters,
        )
        result = await mcp_client.execute_remediation(
            thread_id=state["thread_id"],
            service_name=service,
            action_type=action_type,
            parameters=parameters,
            approval_token=token,
            decision=decision,
            approver_note=human.get("approver_note"),
        )
        elapsed_ms = (time.perf_counter() - start) * 1000
        obs.record_span(
            trace_id=state["thread_id"],
            name="execute_remediation",
            input_data={
                "service_name": service,
                "action_type": action_type,
                "parameters": parameters,
                "decision": decision,
            },
            output_data=result,
            latency_ms=elapsed_ms,
        )
        tool_calls = list(state.get("tool_calls", []))
        tool_calls.append(
            {
                "tool": "execute_remediation",
                "args": {
                    "service_name": service,
                    "action_type": action_type,
                    "parameters": parameters,
                },
                "ok": True,
            }
        )
        events = list(state.get("events", []))
        events.append(
            f"Executed remediation {action_type} on {service} "
            f"(audit_id={result.get('audit_log_id', 'n/a')})"
        )
        return {
            "execution_result": result,
            "tool_calls": tool_calls,
            "events": events,
            "metrics": _merge_metrics(state, "execute_remediation", elapsed_ms),
        }

    async def final_report(state: IncidentState) -> dict[str, Any]:
        diagnosis = state.get("diagnosis") or {}
        proposed = state.get("proposed_action") or {}
        human = state.get("human_decision")
        execution = state.get("execution_result")

        lines = [
            f"## Incident Report — `{state['alert']['service_name']}`",
            f"- **Alert:** `{state['alert']['alert_name']}` ({state['alert']['severity'].upper()})",
            f"- **Root Cause:** {diagnosis.get('root_cause', 'Unknown')}",
            f"- **Confidence:** {diagnosis.get('confidence', 0.0):.0%}",
            f"- **Citations:** {', '.join(diagnosis.get('citations', [])) or 'None'}",
            f"- **Proposed Action:** `{proposed.get('action_type', 'none')}` "
            f"(risk: `{proposed.get('risk_level', 'low')}`)",
        ]
        if execution:
            lines.append(
                f"- **Remediation Executed:** {execution.get('message')} "
                f"(Audit ID: `{execution.get('audit_log_id')}`)"
            )
        elif human and human.get("decision") == "rejected":
            lines.append(
                f"- **Remediation Status:** Rejected by human operator "
                f"({human.get('approver_note') or 'no note provided'})."
            )
        else:
            lines.append("- **Remediation Status:** Read-only triage (no mutation required).")

        summary = "\n".join(lines)
        events = list(state.get("events", []))
        events.append("Generated final incident report")
        obs.flush()
        return {
            "final_summary": summary,
            "events": events,
        }

    builder = StateGraph(IncidentState)
    builder.add_node("triage_alert", triage_alert)
    builder.add_node("hybrid_retrieve", hybrid_retrieve)
    builder.add_node("mcp_investigate", mcp_investigate)
    builder.add_node("diagnose_and_plan", diagnose_and_plan)
    builder.add_node("human_approval_gate", human_approval_gate)
    builder.add_node("execute_remediation", execute_remediation)
    builder.add_node("final_report", final_report)

    builder.add_edge(START, "triage_alert")
    builder.add_edge("triage_alert", "hybrid_retrieve")
    builder.add_edge("hybrid_retrieve", "mcp_investigate")
    builder.add_edge("mcp_investigate", "diagnose_and_plan")
    builder.add_conditional_edges(
        "diagnose_and_plan",
        route_after_diagnosis,
        {
            "hybrid_retrieve": "hybrid_retrieve",
            "human_approval_gate": "human_approval_gate",
            "final_report": "final_report",
        },
    )
    builder.add_conditional_edges(
        "human_approval_gate",
        route_after_approval,
        {
            "execute_remediation": "execute_remediation",
            "final_report": "final_report",
        },
    )
    builder.add_edge("execute_remediation", "final_report")
    builder.add_edge("final_report", END)

    return builder.compile(checkpointer=checkpointer)
