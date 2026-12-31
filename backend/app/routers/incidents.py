from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from langgraph.types import Command
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from backend.app.agent.checkpointer import get_checkpointer
from backend.app.agent.graph import build_incident_graph
from backend.app.config import Settings, get_settings
from backend.app.llm.chat import get_llm_provider
from backend.app.mcp_client import RunbookOpsMCPClient
from backend.app.observability import get_tracer
from backend.app.rag.retriever import HybridRetriever
from backend.app.routers.rag import get_retriever_dep
from backend.app.schemas import AlertPayload, HumanDecision

router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


class TriageRequest(BaseModel):
    alert: AlertPayload
    thread_id: str | None = None


class IncidentStateResponse(BaseModel):
    thread_id: str
    status: Literal["awaiting_approval", "completed", "in_progress"]
    trace_url: str | None = None
    metrics: dict[str, Any] = {}
    diagnosis: dict[str, Any] | None = None
    proposed_action: dict[str, Any] | None = None
    approval_id: str | None = None
    human_decision: dict[str, Any] | None = None
    execution_result: dict[str, Any] | None = None
    final_summary: str | None = None
    events: list[str] = []


def get_incident_graph_dep(
    settings: Annotated[Settings, Depends(get_settings)],
    retriever: Annotated[HybridRetriever, Depends(get_retriever_dep)],
):
    try:
        llm = get_llm_provider(settings)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    mcp_client = RunbookOpsMCPClient(settings.mcp_server_url)
    return build_incident_graph(
        retriever=retriever,
        mcp_client=mcp_client,
        llm=llm,
        approval_secret=settings.hitl_approval_secret,
        checkpointer=get_checkpointer(),
        tracer=get_tracer(settings),
    )


def _extract_interrupt_value(interrupt_obj: Any) -> Any:
    if isinstance(interrupt_obj, (list, tuple)) and interrupt_obj:
        first = interrupt_obj[0]
        return getattr(first, "value", first)
    return getattr(interrupt_obj, "value", interrupt_obj)


def _awaits_approval(snapshot: Any) -> bool:
    """True only while paused at the gate.

    A run that failed after the gate also has a pending node, but resuming it would replay the
    decision already stored, even if the operator now sends a rejection.
    """
    return "human_approval_gate" in snapshot.next


async def _stream_graph_events(
    graph: Any,
    input_payload: Any,
    thread_id: str,
) -> AsyncIterator[dict[str, str]]:
    config = {"configurable": {"thread_id": thread_id}}
    yield {
        "event": "started",
        "data": json.dumps({"thread_id": thread_id}),
    }

    interrupted = False
    try:
        async for chunk in graph.astream(input_payload, config=config, stream_mode="updates"):
            if "__interrupt__" in chunk:
                interrupted = True
                payload = _extract_interrupt_value(chunk["__interrupt__"])
                yield {
                    "event": "approval_required",
                    "data": json.dumps(payload, default=str),
                }
            else:
                for node_name, node_output in chunk.items():
                    yield {
                        "event": "node_update",
                        "data": json.dumps(
                            {
                                "thread_id": thread_id,
                                "node": node_name,
                                "output": node_output,
                            },
                            default=str,
                        ),
                    }

        if not interrupted:
            snapshot = await graph.aget_state(config)
            values = snapshot.values if snapshot else {}
            yield {
                "event": "completed",
                "data": json.dumps(
                    {
                        "thread_id": thread_id,
                        "trace_url": values.get("trace_url"),
                        "metrics": values.get("metrics", {}),
                        "diagnosis": values.get("diagnosis"),
                        "proposed_action": values.get("proposed_action"),
                        "human_decision": values.get("human_decision"),
                        "execution_result": values.get("execution_result"),
                        "final_summary": values.get("final_summary"),
                        "events": values.get("events", []),
                    },
                    default=str,
                ),
            }
    except Exception as exc:
        yield {
            "event": "error",
            "data": json.dumps({"thread_id": thread_id, "detail": str(exc)}),
        }


@router.post("/triage")
async def triage_incident_sse(
    request: TriageRequest,
    graph: Annotated[Any, Depends(get_incident_graph_dep)],
) -> EventSourceResponse:
    thread_id = request.thread_id or f"inc-{uuid.uuid4().hex[:10]}"
    initial_state = {
        "thread_id": thread_id,
        "alert": request.alert.model_dump(mode="json"),
        "retry_count": 0,
        "needs_retry": False,
        "tool_calls": [],
        "events": [],
        # A reused thread still holds the outcome of its previous run.
        "human_decision": None,
        "execution_result": None,
        "final_summary": None,
    }
    return EventSourceResponse(_stream_graph_events(graph, initial_state, thread_id))


@router.post("/{thread_id}/resume")
async def resume_incident_sse(
    thread_id: str,
    decision: HumanDecision,
    graph: Annotated[Any, Depends(get_incident_graph_dep)],
) -> EventSourceResponse:
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(config)
    if not snapshot or not snapshot.values:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident thread '{thread_id}' not found",
        )
    if not _awaits_approval(snapshot):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Incident thread '{thread_id}' is not paused awaiting approval",
        )
    if decision.approval_id != snapshot.values["approval_id"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Incident thread '{thread_id}' has a newer proposal than the one decided on",
        )

    # Answer only the interrupt checked above. If a newer proposal replaces it in the meantime,
    # the graph pauses on that one instead of applying this decision to it.
    answer = Command(resume={snapshot.interrupts[0].id: decision.model_dump()})
    return EventSourceResponse(_stream_graph_events(graph, answer, thread_id))


@router.get("/{thread_id}/state", response_model=IncidentStateResponse)
async def get_incident_state(
    thread_id: str,
    graph: Annotated[Any, Depends(get_incident_graph_dep)],
) -> IncidentStateResponse:
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(config)
    if not snapshot or not snapshot.values:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident thread '{thread_id}' not found",
        )

    values = snapshot.values
    if _awaits_approval(snapshot):
        state_status: Literal["awaiting_approval", "completed", "in_progress"] = (
            "awaiting_approval"
        )
    elif values.get("final_summary"):
        state_status = "completed"
    else:
        state_status = "in_progress"

    return IncidentStateResponse(
        thread_id=thread_id,
        status=state_status,
        trace_url=values.get("trace_url"),
        metrics=values.get("metrics", {}),
        diagnosis=values.get("diagnosis"),
        proposed_action=values.get("proposed_action"),
        approval_id=values.get("approval_id"),
        human_decision=values.get("human_decision"),
        execution_result=values.get("execution_result"),
        final_summary=values.get("final_summary"),
        events=values.get("events", []),
    )
