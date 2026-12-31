---
slug: rb-001-checkout-pg-pool
title: "RB-001: Checkout API PostgreSQL Connection Pool Exhaustion (ERR_PG_POOL_MAX)"
doc_type: runbook
service_name: checkout-api
tags: [checkout-api, postgres, connection-pool, 503, rollback]
---

# RB-001: Checkout API PostgreSQL Connection Pool Exhaustion

## Symptoms & Alert Signatures
- Alert: `HighErrorRate503` or `PostgresPoolSaturation` on `checkout-api`.
- Error codes in logs: `ERR_PG_POOL_MAX`, `PSYCOPG_POOL_TIMEOUT`, `HTTP_503_UPSTREAM_TIMEOUT`.
- Users cannot complete cart checkout; p99 latency jumps above 4500ms while CPU remains below 40%.

## Diagnostic Checklist
1. Check `get_service_health(service_name="checkout-api")` to confirm degraded status and current version.
2. Call `list_recent_deploys(service_name="checkout-api")` to verify whether a release was rolled out within the last 60 minutes.
3. Call `query_error_logs(service_name="checkout-api", level="ERROR")` and look for `ERR_PG_POOL_MAX` or unclosed transaction warnings (`IDLE_IN_TRANSACTION_TIMEOUT`).

## Root Cause Patterns
- **Recent Release Regression:** A new deployment introduces a long-running query or forgets to release a connection inside an async context manager, exhausting `max_size=20` per pod.
- **Traffic Spike:** Flash sale traffic exceeds connection budget across replicas without a recent deploy.

## Approved Remediation Actions (HITL Required)
- **If a deploy occurred within the last 60 minutes:** Propose `rollback_deploy` to `previous_version` (Risk: `high`). Rolling back immediately restores the known-good connection handling.
- **If NO recent deploy occurred and replicas < 8:** Propose `scale_replicas` increasing replicas by +2 (up to max 8) only after verifying RDS `max_connections` headroom (Risk: `medium`).
- **Do NOT** restart all pods simultaneously without rolling back a faulty release, as the pool will saturate again within 90 seconds.
