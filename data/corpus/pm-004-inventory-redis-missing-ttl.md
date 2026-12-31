---
slug: pm-004-inventory-redis-missing-ttl
title: "PM-004: Postmortem — Inventory Service Redis OOM After v1.8.0 Cache Key Refactor"
doc_type: postmortem
service_name: inventory-service
tags: [postmortem, inventory-service, redis, oom, ttl]
---

# PM-004: Inventory Service Redis OOM After v1.8.0 Cache Key Refactor

## Incident Summary
- **Severity:** SEV-2 (Duration: 28 minutes)
- **Impact:** Redis hit `maxmemory` and started evicting active stock keys (`REDIS_OOM_EVICTION`), causing p99 stock lookup latency to spike from 18ms to 1900ms.

## Root Cause
Release `v1.8.0` refactored the SKU reservation cache to use `SET sku:{id}:hold` without passing `ex=300`, creating unbounded permanent keys in Redis.

## Resolution & Lessons Learned
- Rolling back `inventory-service` stopped unbounded key creation and stabilized eviction rates within 6 minutes.
- **Key Lesson:** Correlate `REDIS_OOM_EVICTION` with `list_recent_deploys` first; if a deploy occurred recently, rollback before scaling.
