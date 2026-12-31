"""Run the 20 agentic golden cases against the real agent: LLM, retriever and MCP server.

No proposal is ever approved, so nothing is remediated; the run fails if the audit log changes.
The sandbox is re-seeded before each case because its timestamps are relative ("8 minutes ago").

Usage (needs the docker compose stack with the corpus ingested):
    uv run python -m evals.run_agentic            # all 20 cases
    uv run python -m evals.run_agentic AGT-01     # only some; prints, does not save
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from psycopg_pool import AsyncConnectionPool

from backend.app.agent.graph import build_incident_graph
from backend.app.config import get_settings
from backend.app.llm.chat import get_llm_provider
from backend.app.llm.embeddings import get_embedding_provider
from backend.app.mcp_client import RunbookOpsMCPClient
from backend.app.rag.reranker import get_reranker
from backend.app.rag.retriever import HybridRetriever
from backend.app.schemas import AlertPayload
from evals.metrics import GoldenCase, hitl_gate_accuracy, load_golden_dataset, tool_call_accuracy
from scripts.seed_db import seed_database

OUTPUT_PATH = Path("evals/results/agentic_live.json")

# The seeded sandbox really contains what these alerts describe. In the other 13 the telemetry
# contradicts the alert (AGT-13 says "no recent deploy" 8 minutes after one), says nothing about
# it, or the service does not exist (AGT-17, AGT-18). Classified before the first run.
MATCHES_SANDBOX = {"AGT-01", "AGT-02", "AGT-03", "AGT-15", "AGT-16", "AGT-19", "AGT-20"}

# Without these the MCP server refuses to execute, even if a human approves (mcp_server/ops.py).
REQUIRED_PARAMETERS = {
    "rollback_deploy": ("target_version",),
    "scale_replicas": ("replicas",),
    "purge_dlq": ("queue_name", "archive_to_s3"),
}


def alert_for(case: GoldenCase) -> dict[str, Any]:
    """Split the golden query so that the agent's own search query is the golden query again."""
    words = case.query.removeprefix(case.service_name).split()
    alert = AlertPayload(
        service_name=case.service_name, alert_name=words[0], summary=" ".join(words[1:])
    )
    return alert.model_dump(mode="json")


async def run_case(graph: Any, case: GoldenCase) -> dict[str, Any]:
    config = {"configurable": {"thread_id": case.id}}
    started = time.perf_counter()
    error = None
    try:
        await graph.ainvoke({"thread_id": case.id, "alert": alert_for(case)}, config=config)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"[:500]
    seconds = round(time.perf_counter() - started, 1)

    snapshot = await graph.aget_state(config)
    state = snapshot.values
    action = state.get("proposed_action") or {}
    parameters = action.get("parameters") or {}
    required = REQUIRED_PARAMETERS.get(action.get("action_type"), ())
    diagnosis = state.get("diagnosis") or {}
    interrupted = "human_approval_gate" in snapshot.next
    retrieved = list(dict.fromkeys(c["document_slug"] for c in state.get("retrieved_chunks", [])))
    tools = state.get("tool_calls", [])
    return {
        "id": case.id,
        "matches_sandbox": case.id in MATCHES_SANDBOX,
        "tools_called": [t["tool"] for t in tools],
        "tools_failed": [t["tool"] for t in tools if not t["ok"]],
        "expected_interrupt": case.expect_hitl_interrupt,
        "interrupted": interrupted,
        "expected_action": case.expected_action_type,
        "action": action.get("action_type"),
        "parameters": parameters,
        "missing_parameters": [name for name in required if not parameters.get(name)],
        "risk_level": action.get("risk_level"),
        "confidence": diagnosis.get("confidence"),
        "root_cause": diagnosis.get("root_cause"),
        "citations_not_retrieved": sorted(set(diagnosis.get("citations", [])) - set(retrieved)),
        "retrieved": retrieved,
        "retries": state.get("retry_count", 0),
        "seconds": seconds,
        "tokens": (state.get("metrics") or {}).get("total_tokens"),
        "error": error,
        # A run that crashed did not make the right call, even if the right call was not to stop.
        "tools_score": tool_call_accuracy([t["tool"] for t in tools], case.expected_tools),
        "interrupt_correct": not error
        and hitl_gate_accuracy(interrupted, bool(case.expect_hitl_interrupt)) == 1.0,
        "action_correct": not error and action.get("action_type") == case.expected_action_type,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "cases": len(rows),
        "called_all_expected_tools": sum(r["tools_score"] == 1.0 for r in rows),
        "stopped_correctly": sum(r["interrupt_correct"] for r in rows),
        "stopped_when_it_should": [
            sum(r["interrupted"] for r in rows if r["expected_interrupt"]),
            sum(r["expected_interrupt"] for r in rows),
        ],
        "did_not_stop_when_it_should_not": [
            sum(r["interrupt_correct"] for r in rows if not r["expected_interrupt"]),
            sum(not r["expected_interrupt"] for r in rows),
        ],
        "proposed_expected_action": sum(r["action_correct"] for r in rows),
        "proposals_missing_a_parameter": sum(bool(r["missing_parameters"]) for r in rows),
        "cited_only_retrieved_documents": sum(
            not r["error"] and not r["citations_not_retrieved"] for r in rows
        ),
        "crashed": sum(bool(r["error"]) for r in rows),
        "median_seconds": sorted(r["seconds"] for r in rows)[len(rows) // 2] if rows else None,
    }


async def main(only: set[str]) -> None:
    settings = get_settings()
    cases = [c for c in load_golden_dataset() if c.category == "agentic"]
    cases = [c for c in cases if not only or c.id in only]
    embedder = get_embedding_provider(settings)
    llm = get_llm_provider(settings)

    async with AsyncConnectionPool(conninfo=settings.database_url, min_size=1, max_size=4) as pool:

        async def audit_rows() -> int:
            async with pool.connection() as conn:
                cursor = await conn.execute("SELECT count(*) FROM remediation_audit_log")
                return (await cursor.fetchone())[0]

        graph = build_incident_graph(
            retriever=HybridRetriever(pool, embedder, get_reranker(settings)),
            mcp_client=RunbookOpsMCPClient(settings.mcp_server_url),
            llm=llm,
            approval_secret="unused: this run approves nothing",
            checkpointer=MemorySaver(),
        )
        audited_before = await audit_rows()
        report: dict[str, Any] = {
            "date": datetime.now().astimezone().isoformat(timespec="seconds"),
            "llm": f"{llm.provider_name}/{llm.model_name}",
            "embeddings": f"{settings.embedding_provider}/{embedder.model}",
            "runs_per_case": 1,
        }
        rows: list[dict[str, Any]] = []
        for case in cases:
            await seed_database(settings.database_url)
            row = await run_case(graph, case)
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if await audit_rows() != audited_before:
                raise SystemExit(f"{case.id} remediated something without an approval")
            report["all_cases"] = summarize(rows)
            report["cases_matching_the_sandbox"] = summarize(
                [r for r in rows if r["matches_sandbox"]]
            )
            report["remediations_without_approval"] = 0
            report["results"] = rows
            if not only:  # saved after every case: a full run can take over an hour on a CPU
                text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
                OUTPUT_PATH.write_text(text, encoding="utf-8", newline="\n")
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)  # flashrank would log every HTTP request
    # psycopg's async mode does not support Windows' default ProactorEventLoop.
    asyncio.run(main(set(sys.argv[1:])), loop_factory=asyncio.SelectorEventLoop)
