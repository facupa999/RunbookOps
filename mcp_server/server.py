from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any, Literal

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from psycopg_pool import AsyncConnectionPool

from backend.app.security import require_approval_secret
from mcp_server.ops import (
    ActionType,
    LogLevel,
    fetch_error_logs,
    fetch_recent_deploys,
    fetch_service_health,
    run_remediation,
    search_runbooks_db,
)

DEFAULT_DATABASE_URL = "postgresql://runbookops:runbookops_dev@localhost:5432/runbookops"

_pool: AsyncConnectionPool | None = None


def _approval_secret() -> str:
    # An unset APP_ENV counts as production, so forgetting it never enables the dev secret.
    return require_approval_secret(
        os.getenv("HITL_APPROVAL_SECRET"), os.getenv("APP_ENV", "production")
    )


async def _get_pool() -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        db_url = os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
        _pool = AsyncConnectionPool(conninfo=db_url, min_size=1, max_size=8, open=False)
        await _pool.open(wait=True, timeout=5.0)
    return _pool


@contextmanager
def _refusals_reach_the_caller() -> Iterator[None]:
    """MCP only forwards ToolError messages; any other exception reaches the client as a crash."""
    try:
        yield
    except (LookupError, PermissionError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


@asynccontextmanager
async def _lifespan(_server: MCPServer):
    try:
        yield
    finally:
        global _pool
        if _pool is not None:
            await _pool.close()
            _pool = None


mcp = MCPServer(
    name="RunbookOps MCP Server",
    instructions=(
        "Operational SRE tools for inspecting service health, recent deployments, error logs, "
        "searching runbooks, and executing HITL-approved remediations."
    ),
    version="0.1.0",
    lifespan=_lifespan,
)


@mcp.tool()
async def get_service_health(service_name: str) -> dict[str, Any]:
    """Return current health, version, replicas, tier, and owner team for a microservice."""
    pool = await _get_pool()
    with _refusals_reach_the_caller():
        async with pool.connection() as conn:
            result = await fetch_service_health(conn, service_name)
    return result.model_dump()


@mcp.tool()
async def list_recent_deploys(service_name: str, limit: int = 5) -> list[dict[str, Any]]:
    """Return the most recent deployments (with version and previous_version) for a service."""
    pool = await _get_pool()
    async with pool.connection() as conn:
        deploys = await fetch_recent_deploys(conn, service_name, limit=limit)
    return [d.model_dump() for d in deploys]


@mcp.tool()
async def query_error_logs(
    service_name: str,
    level: LogLevel = "ERROR",
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Return recent logs (WARN/ERROR/FATAL) including structured error_code for a service."""
    pool = await _get_pool()
    async with pool.connection() as conn:
        logs = await fetch_error_logs(conn, service_name, level=level, limit=limit)
    return [entry.model_dump() for entry in logs]


@mcp.tool()
async def search_runbooks(
    query: str,
    service_name: str | None = None,
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """Search indexed SRE runbooks, postmortems, and ADRs using PostgreSQL full-text search."""
    pool = await _get_pool()
    async with pool.connection() as conn:
        hits = await search_runbooks_db(conn, query=query, service_name=service_name, top_k=top_k)
    return [hit.model_dump() for hit in hits]


@mcp.tool()
async def execute_remediation(
    thread_id: str,
    service_name: str,
    action_type: ActionType,
    parameters: dict[str, Any],
    approval_token: str,
    decision: Literal["approved", "edited"] = "approved",
    approver_note: str | None = None,
) -> dict[str, Any]:
    """Execute a HITL-approved remediation action after verifying the HMAC approval_token."""
    secret = _approval_secret()
    pool = await _get_pool()
    with _refusals_reach_the_caller():
        async with pool.connection() as conn:
            result = await run_remediation(
                conn=conn,
                secret=secret,
                thread_id=thread_id,
                service_name=service_name,
                action_type=action_type,
                parameters=parameters,
                approval_token=approval_token,
                decision=decision,
                approver_note=approver_note,
            )
    return result.model_dump()


def create_mcp_asgi_app():
    _approval_secret()  # fail at startup, not on the first remediation
    return mcp.streamable_http_app(host="0.0.0.0", stateless_http=True)


if __name__ == "__main__":
    host = os.getenv("MCP_HOST", "0.0.0.0")
    port = int(os.getenv("MCP_PORT", "8001"))
    uvicorn.run(create_mcp_asgi_app(), host=host, port=port)
