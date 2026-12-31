---
slug: rb-004-auth-jwks-stale
title: "RB-004: Auth Gateway Stale JWKS Cache & 401 Token Rejection Storm"
doc_type: runbook
service_name: auth-gateway
tags: [auth-gateway, jwt, jwks, 401, restart]
---

# RB-004: Auth Gateway Stale JWKS Cache & 401 Token Rejection Storm

## Symptoms & Alert Signatures
- Alert: `Auth401Spike` on `auth-gateway`.
- Error codes in logs: `JWT_JWKS_STALE_KEY`, `KID_NOT_FOUND_IN_KEYSET`.
- Authenticated users are suddenly logged out or receive HTTP 401 across all API endpoints right after an IdP key rotation.

## Diagnostic Checklist
1. Check `get_service_health(service_name="auth-gateway")`.
2. Inspect `query_error_logs(service_name="auth-gateway", level="ERROR")` for `KID_NOT_FOUND_IN_KEYSET` or `JWT_JWKS_STALE_KEY`.
3. Confirm via `list_recent_deploys(service_name="auth-gateway")` that no auth middleware code changed.

## Root Cause
`auth-gateway` caches the Identity Provider JWKS JSON in memory for 6 hours without background refresh when an unknown `kid` is encountered. After scheduled key rotation, pods serve stale keys until restarted.

## Approved Remediation Actions (HITL Required)
- **If `JWT_JWKS_STALE_KEY` / `KID_NOT_FOUND_IN_KEYSET` is present:** Propose `restart_service` with `rolling=true` to force immediate JWKS cache reload on startup (Risk: `medium`).
- **Do NOT** rollback `auth-gateway` unless a deploy occurred in the last 30 minutes, as older versions have the same static TTL cache behavior.
