from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel

from backend.app.security import verify_approval_token

ActionType = Literal["rollback_deploy", "scale_replicas", "restart_service", "purge_dlq"]
LogLevel = Literal["WARN", "ERROR", "FATAL"]


class ServiceHealth(BaseModel):
    service_name: str
    owner_team: str
    tier: str
    current_version: str
    replicas: int
    status: str
    updated_at: str


class DeploymentRecord(BaseModel):
    id: str
    service_name: str
    version: str
    previous_version: str
    commit_sha: str
    author: str
    status: str
    deployed_at: str


class ServiceLogRecord(BaseModel):
    id: int
    service_name: str
    level: str
    error_code: str | None
    message: str
    logged_at: str


class RunbookSearchHit(BaseModel):
    chunk_id: str
    document_slug: str
    document_title: str
    score: float
    content: str


class RemediationResult(BaseModel):
    status: Literal["executed", "rejected"]
    service_name: str
    action_type: ActionType
    previous_state: dict[str, Any]
    new_state: dict[str, Any]
    audit_log_id: str
    message: str


async def fetch_service_health(conn: Any, service_name: str) -> ServiceHealth:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT name, owner_team, tier, current_version, replicas, status, updated_at
            FROM services
            WHERE name = %s
            """,
            (service_name,),
        )
        row = await cur.fetchone()

    if row is None:
        raise LookupError(f"Service '{service_name}' not found")

    return ServiceHealth(
        service_name=row[0],
        owner_team=row[1],
        tier=row[2],
        current_version=row[3],
        replicas=int(row[4]),
        status=row[5],
        updated_at=row[6].isoformat() if hasattr(row[6], "isoformat") else str(row[6]),
    )


async def fetch_recent_deploys(
    conn: Any, service_name: str, limit: int = 5
) -> list[DeploymentRecord]:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT id::text, service_name, version, previous_version,
                   commit_sha, author, status, deployed_at
            FROM deployments
            WHERE service_name = %s
            ORDER BY deployed_at DESC
            LIMIT %s
            """,
            (service_name, limit),
        )
        rows = await cur.fetchall()

    return [
        DeploymentRecord(
            id=row[0],
            service_name=row[1],
            version=row[2],
            previous_version=row[3],
            commit_sha=row[4],
            author=row[5],
            status=row[6],
            deployed_at=row[7].isoformat() if hasattr(row[7], "isoformat") else str(row[7]),
        )
        for row in rows
    ]


async def fetch_error_logs(
    conn: Any,
    service_name: str,
    level: LogLevel = "ERROR",
    limit: int = 10,
) -> list[ServiceLogRecord]:
    allowed_levels = {
        "WARN": ("WARN", "ERROR", "FATAL"),
        "ERROR": ("ERROR", "FATAL"),
        "FATAL": ("FATAL",),
    }[level]

    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT id, service_name, level, error_code, message, logged_at
            FROM service_logs
            WHERE service_name = %s AND level = ANY(%s)
            ORDER BY logged_at DESC
            LIMIT %s
            """,
            (service_name, list(allowed_levels), limit),
        )
        rows = await cur.fetchall()

    return [
        ServiceLogRecord(
            id=int(row[0]),
            service_name=row[1],
            level=row[2],
            error_code=row[3],
            message=row[4],
            logged_at=row[5].isoformat() if hasattr(row[5], "isoformat") else str(row[5]),
        )
        for row in rows
    ]


async def search_runbooks_db(
    conn: Any,
    query: str,
    service_name: str | None = None,
    top_k: int = 5,
) -> list[RunbookSearchHit]:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            WITH q AS (
                SELECT websearch_to_tsquery('english', %s) AS tsq
            )
            SELECT
                dc.id::text AS chunk_id,
                d.slug AS document_slug,
                d.title AS document_title,
                ts_rank_cd(dc.content_tsv, q.tsq) AS score,
                dc.content
            FROM document_chunks dc
            JOIN documents d ON d.id = dc.document_id
            CROSS JOIN q
            WHERE dc.content_tsv @@ q.tsq
              AND (%s::text IS NULL OR d.service_name = %s OR d.service_name = 'platform-global')
            ORDER BY score DESC
            LIMIT %s
            """,
            (query, service_name, service_name, top_k),
        )
        rows = await cur.fetchall()

    return [
        RunbookSearchHit(
            chunk_id=row[0],
            document_slug=row[1],
            document_title=row[2],
            score=round(float(row[3]), 6),
            content=row[4],
        )
        for row in rows
    ]


async def _consume_approval(conn: Any, approval_id: str, thread_id: str) -> None:
    """Burn the approval inside the remediation's transaction: both are committed, or neither.

    A concurrent replay waits on the primary key until this transaction ends.
    """
    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO used_approvals (approval_id, thread_id)
            VALUES (%s, %s)
            ON CONFLICT (approval_id) DO NOTHING
            RETURNING approval_id
            """,
            (approval_id, thread_id),
        )
        if await cur.fetchone() is None:
            raise PermissionError("This HITL approval_token was already used")


async def run_remediation(
    conn: Any,
    secret: str,
    thread_id: str,
    service_name: str,
    action_type: ActionType,
    parameters: dict[str, Any],
    approval_token: str,
    decision: Literal["approved", "edited"] = "approved",
    approver_note: str | None = None,
) -> RemediationResult:
    """Execute one HITL-approved remediation, at most once, and record it in the audit log."""
    approval_id = verify_approval_token(
        secret=secret,
        token=approval_token,
        thread_id=thread_id,
        service_name=service_name,
        action_type=action_type,
        parameters=parameters,
    )
    if approval_id is None:
        raise PermissionError(
            "Invalid or expired HITL approval_token for this "
            "(thread_id, service_name, action_type, parameters)"
        )
    await _consume_approval(conn, approval_id, thread_id)

    health = await fetch_service_health(conn, service_name)
    previous_state = {
        "current_version": health.current_version,
        "replicas": health.replicas,
        "status": health.status,
    }
    new_state = dict(previous_state)

    if action_type == "rollback_deploy":
        target_version = str(parameters.get("target_version", "")).strip()
        if not target_version:
            raise ValueError("rollback_deploy requires 'target_version' in parameters")
        new_state["current_version"] = target_version
        new_state["status"] = "healthy"
        message = (
            f"Rolled back {service_name} from {health.current_version} to {target_version}."
        )
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE services
                SET current_version = %s, status = 'healthy', updated_at = now()
                WHERE name = %s
                """,
                (target_version, service_name),
            )
            await cur.execute(
                """
                UPDATE deployments
                SET status = 'rolled_back'
                WHERE service_name = %s AND version = %s AND status = 'active'
                """,
                (service_name, health.current_version),
            )

    elif action_type == "scale_replicas":
        if "replicas" not in parameters:
            raise ValueError("scale_replicas requires 'replicas' in parameters")
        target_replicas = int(parameters["replicas"])
        min_replicas = 2 if health.tier == "tier-1" else 1
        if target_replicas < min_replicas or target_replicas > 10:
            raise ValueError(
                f"Replica count {target_replicas} violates policy bounds "
                f"[{min_replicas}, 10] for {health.tier}"
            )
        new_state["replicas"] = target_replicas
        new_state["status"] = "healthy"
        message = f"Scaled {service_name} from {health.replicas} to {target_replicas} replicas."
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE services
                SET replicas = %s, status = 'healthy', updated_at = now()
                WHERE name = %s
                """,
                (target_replicas, service_name),
            )

    elif action_type == "restart_service":
        rolling = bool(parameters.get("rolling", True))
        if not rolling:
            raise ValueError("Policy violation: restart_service requires rolling=true")
        new_state["status"] = "healthy"
        message = f"Executed rolling restart on {service_name}; in-memory caches refreshed."
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE services SET status = 'healthy', updated_at = now() WHERE name = %s",
                (service_name,),
            )

    elif action_type == "purge_dlq":
        queue_name = str(parameters.get("queue_name", "")).strip()
        archive_to_s3 = bool(parameters.get("archive_to_s3", False))
        if not queue_name:
            raise ValueError("purge_dlq requires 'queue_name' in parameters")
        if not archive_to_s3:
            raise ValueError("Policy violation: purge_dlq requires archive_to_s3=true")
        new_state["status"] = "healthy"
        new_state["dlq_purged"] = queue_name
        message = f"Archived poison-pill messages to S3 and purged {queue_name}."
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE services SET status = 'healthy', updated_at = now() WHERE name = %s",
                (service_name,),
            )

    result_payload = {
        "previous_state": previous_state,
        "new_state": new_state,
        "message": message,
    }
    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO remediation_audit_log (
                thread_id, service_name, action_type, parameters,
                decision, approver_note, result
            )
            VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s::jsonb)
            RETURNING id::text
            """,
            (
                thread_id,
                service_name,
                action_type,
                json.dumps(parameters),
                decision,
                approver_note,
                json.dumps(result_payload),
            ),
        )
        audit_row = await cur.fetchone()

    await conn.commit()
    audit_id = str(audit_row[0]) if audit_row else "unknown"

    return RemediationResult(
        status="executed",
        service_name=service_name,
        action_type=action_type,
        previous_state=previous_state,
        new_state=new_state,
        audit_log_id=audit_id,
        message=message,
    )
