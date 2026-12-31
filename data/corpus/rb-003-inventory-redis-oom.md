---
slug: rb-003-inventory-redis-oom
title: "RB-003: Inventory Service Redis OOM Evictions & Cache Stampede"
doc_type: runbook
service_name: inventory-service
tags: [inventory-service, redis, oom, cache, scale]
---

# RB-003: Inventory Service Redis OOM Evictions & Cache Stampede

## Symptoms & Alert Signatures
- Alert: `RedisMemoryCritical` or `InventoryLatencyHigh` on `inventory-service`.
- Error codes in logs: `REDIS_OOM_EVICTION`, `CACHE_STAMPEDE_LOCK_TIMEOUT`.
- Product availability checks slow down; fallback queries hit primary PostgreSQL stock tables.

## Diagnostic Checklist
1. Verify `get_service_health(service_name="inventory-service")`.
2. Check `list_recent_deploys(service_name="inventory-service")` for missing TTL regressions (keys written without `EX` expiration).
3. Inspect `query_error_logs(service_name="inventory-service", level="ERROR")` for `REDIS_OOM_EVICTION` or `TTL_MISSING_WARNING`.

## Approved Remediation Actions (HITL Required)
- **If a recent deploy removed cache TTLs:** Propose `rollback_deploy` to `previous_version` (Risk: `high`).
- **If no recent deploy and read traffic spiked (flash sale):** Propose `scale_replicas` to absorb in-memory local L1 cache pressure (Risk: `medium`).
- **If single pod memory leak is isolated:** Propose `restart_service` with rolling strategy (Risk: `medium`).
