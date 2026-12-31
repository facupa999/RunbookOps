from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from backend.app.security import mint_approval_token, verify_approval_token
from mcp_server.ops import run_remediation
from mcp_server.server import create_mcp_asgi_app, mcp

APPROVED = {
    "thread_id": "thr-123",
    "service_name": "checkout-api",
    "action_type": "rollback_deploy",
    "parameters": {"target_version": "v2.14.2", "reason": "pool leak"},
}


def test_token_verifies_only_what_was_approved():
    issued = 1_700_000_000
    token = mint_approval_token("secret", "appr-1", **APPROVED, ttl_seconds=300, now_ts=issued)

    def verify(secret: str = "secret", now_ts: int = issued + 100, **changes):
        return verify_approval_token(secret, token, **{**APPROVED, **changes}, now_ts=now_ts)

    assert verify() == "appr-1"
    assert verify(parameters={"reason": "pool leak", "target_version": "v2.14.2"}) == "appr-1"

    assert verify(parameters={**APPROVED["parameters"], "target_version": "v2.14.1"}) is None
    assert verify(parameters={**APPROVED["parameters"], "force": True}) is None
    assert verify(parameters={}) is None
    assert verify(thread_id="thr-124") is None
    assert verify(service_name="payments-worker") is None
    assert verify(action_type="restart_service") is None
    assert verify(secret="other-secret") is None
    assert verify(now_ts=issued + 301) is None


def test_token_parts_cannot_be_swapped_or_malformed():
    token = mint_approval_token("secret", "appr-1", **APPROVED)
    approval_id, expires_at, signature = token.split(".")
    for forged in (
        f"appr-2.{expires_at}.{signature}",
        f"{approval_id}.{int(expires_at) + 600}.{signature}",
        f"{approval_id}.{expires_at}.",
        f"{approval_id}.never.{signature}",
        "bad.token",
        "",
    ):
        assert verify_approval_token("secret", forged, **APPROVED) is None


async def test_mcp_server_registers_all_five_tools():
    tools = await mcp.list_tools()
    tool_names = {tool.name for tool in tools}
    assert tool_names == {
        "get_service_health",
        "list_recent_deploys",
        "query_error_logs",
        "search_runbooks",
        "execute_remediation",
    }
    asgi_app = create_mcp_asgi_app()
    assert asgi_app is not None


class _FakeCursor:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn
        self._last_row = None

    async def execute(self, sql: str, params=None) -> None:
        self._conn.executed.append((sql.strip(), params))
        if "FROM services" in sql:
            self._last_row = (
                "checkout-api",
                "Core Commerce",
                "tier-1",
                "v2.14.3",
                4,
                "degraded",
                datetime(2026, 12, 8, tzinfo=UTC),
            )
        elif "INSERT INTO used_approvals" in sql:
            self._last_row = (params[0],)
        elif "INSERT INTO remediation_audit_log" in sql:
            self._last_row = ("audit-uuid-001",)
        else:
            self._last_row = None

    async def fetchone(self):
        return self._last_row


class _FakeConn:
    def __init__(self) -> None:
        self.executed: list[tuple[str, object]] = []
        self.committed = False

    @asynccontextmanager
    async def cursor(self):
        yield _FakeCursor(self)

    async def commit(self) -> None:
        self.committed = True


async def test_run_remediation_rejects_invalid_token():
    conn = _FakeConn()
    with pytest.raises(PermissionError, match="Invalid or expired HITL approval_token"):
        await run_remediation(
            conn=conn,
            secret="secret",
            thread_id="thr-1",
            service_name="checkout-api",
            action_type="rollback_deploy",
            parameters={"target_version": "v2.14.2"},
            approval_token="bad.token",
        )


async def test_run_remediation_rollback_executes_and_audits():
    conn = _FakeConn()
    secret = "secret"
    token = mint_approval_token(
        secret=secret,
        approval_id="appr-1",
        thread_id="thr-1",
        service_name="checkout-api",
        action_type="rollback_deploy",
        parameters={"target_version": "v2.14.2"},
    )

    result = await run_remediation(
        conn=conn,
        secret=secret,
        thread_id="thr-1",
        service_name="checkout-api",
        action_type="rollback_deploy",
        parameters={"target_version": "v2.14.2"},
        approval_token=token,
        approver_note="Verified pool leak in v2.14.3",
    )

    assert result.status == "executed"
    assert result.previous_state["current_version"] == "v2.14.3"
    assert result.new_state["current_version"] == "v2.14.2"
    assert result.new_state["status"] == "healthy"
    assert result.audit_log_id == "audit-uuid-001"
    assert conn.committed is True
    assert any("INSERT INTO remediation_audit_log" in sql for sql, _ in conn.executed)


async def test_run_remediation_enforces_safety_policies():
    conn = _FakeConn()
    secret = "secret"

    scale_token = mint_approval_token(
        secret, "appr-2", "thr-2", "checkout-api", "scale_replicas", {"replicas": 1}
    )
    with pytest.raises(ValueError, match="violates policy bounds"):
        await run_remediation(
            conn=conn,
            secret=secret,
            thread_id="thr-2",
            service_name="checkout-api",
            action_type="scale_replicas",
            parameters={"replicas": 1},
            approval_token=scale_token,
        )

    purge = {"queue_name": "payments-events-dlq", "archive_to_s3": False}
    purge_token = mint_approval_token(
        secret, "appr-3", "thr-3", "checkout-api", "purge_dlq", purge
    )
    with pytest.raises(ValueError, match="archive_to_s3=true"):
        await run_remediation(
            conn=conn,
            secret=secret,
            thread_id="thr-3",
            service_name="checkout-api",
            action_type="purge_dlq",
            parameters=purge,
            approval_token=purge_token,
        )
