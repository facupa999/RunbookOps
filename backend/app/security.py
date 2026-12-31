from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

# Published in .env.example and docker-compose.yml, so it only protects a local sandbox.
DEV_APPROVAL_SECRET = "change-me-in-prod-super-secret"
MIN_APPROVAL_SECRET_LENGTH = 32


def require_approval_secret(secret: str | None, app_env: str) -> str:
    """Return the HITL signing secret, or raise instead of running with an unsafe one."""
    if not secret:
        raise RuntimeError("HITL_APPROVAL_SECRET is not set")
    if app_env in ("local", "test"):
        return secret
    if secret == DEV_APPROVAL_SECRET or len(secret) < MIN_APPROVAL_SECRET_LENGTH:
        raise RuntimeError(
            f"HITL_APPROVAL_SECRET is the published dev value or shorter than "
            f"{MIN_APPROVAL_SECRET_LENGTH} characters, which APP_ENV={app_env} does not allow"
        )
    return secret


def _sign(secret: str, *approved: Any) -> str:
    # Canonical JSON: unambiguous field boundaries, and the same bytes for any key order.
    payload = json.dumps(approved, sort_keys=True, separators=(",", ":"))
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def mint_approval_token(
    secret: str,
    approval_id: str,
    thread_id: str,
    service_name: str,
    action_type: str,
    parameters: dict[str, Any],
    ttl_seconds: int = 600,
    now_ts: int | None = None,
) -> str:
    """Create a short-lived HMAC-SHA256 token for one approved remediation and its parameters.

    `approval_id` identifies the proposal the human approved. The MCP server accepts each id once.
    """
    issued_at = int(time.time()) if now_ts is None else now_ts
    expires_at = issued_at + ttl_seconds
    signature = _sign(
        secret, approval_id, expires_at, thread_id, service_name, action_type, parameters
    )
    return f"{approval_id}.{expires_at}.{signature}"


def verify_approval_token(
    secret: str,
    token: str,
    thread_id: str,
    service_name: str,
    action_type: str,
    parameters: dict[str, Any],
    now_ts: int | None = None,
) -> str | None:
    """Return the approval id if the token authorizes exactly this remediation, else None.

    Single use is not checked here: the caller has to record the id it gets back.
    """
    try:
        approval_id, exp_str, provided_sig = token.split(".")
        expires_at = int(exp_str)
    except ValueError:
        return None

    expected_sig = _sign(
        secret, approval_id, expires_at, thread_id, service_name, action_type, parameters
    )
    if not hmac.compare_digest(provided_sig.encode("utf-8"), expected_sig.encode("utf-8")):
        return None

    current_ts = int(time.time()) if now_ts is None else now_ts
    return approval_id if current_ts <= expires_at else None
