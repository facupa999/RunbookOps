---
slug: rb-005-order-events-deadlock
title: "RB-005: Order Events Consumer PostgreSQL Deadlock (40P01) & Consumer Lag"
doc_type: runbook
service_name: order-events-consumer
tags: [order-events-consumer, postgres, deadlock, 40P01, lag]
---

# RB-005: Order Events Consumer PostgreSQL Deadlock & Consumer Lag

## Symptoms & Alert Signatures
- Alert: `OrderConsumerLagCritical` on `order-events-consumer`.
- Error codes in logs: `DEADLOCK_40P01`, `PG_SERIALIZATION_FAILURE`.
- Order status transitions (`PAID -> FULFILLING`) stall while consumer offset lag grows steadily.

## Diagnostic Checklist
1. Run `get_service_health(service_name="order-events-consumer")`.
2. Run `query_error_logs(service_name="order-events-consumer", level="ERROR")` to confirm `DEADLOCK_40P01`.
3. Check `list_recent_deploys(service_name="order-events-consumer")` — deadlocks typically appear when batch size or lock acquisition ordering changes in a release.

## Approved Remediation Actions (HITL Required)
- **If a recent deploy altered batch processing or lock ordering:** Propose `rollback_deploy` to `previous_version` (Risk: `high`).
- **If replicas were scaled too high (> 6) causing lock contention on `orders` table:** Propose `scale_replicas` DOWN to `replicas=3` to reduce concurrent row lock contention (Risk: `medium`).
