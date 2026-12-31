---
slug: rb-002-payments-dlq-backlog
title: "RB-002: Payments Worker SQS DLQ Backlog & Poison Pill Recovery"
doc_type: runbook
service_name: payments-worker
tags: [payments-worker, sqs, dlq, idempotency, purge]
---

# RB-002: Payments Worker SQS DLQ Backlog & Poison Pill Recovery

## Symptoms & Alert Signatures
- Alert: `SQSDLQDepthHigh` or `PaymentWebhookLag` on `payments-worker`.
- Error codes in logs: `SQS_VISIBILITY_TIMEOUT_EXCEEDED`, `STRIPE_IDEMPOTENCY_CONFLICT`, `SCHEMA_VALIDATION_DLQ`.
- Order confirmation emails and invoice statuses lag behind successful card charges.

## Diagnostic Checklist
1. Check `get_service_health(service_name="payments-worker")`.
2. Inspect `query_error_logs(service_name="payments-worker", level="ERROR")` to distinguish between:
   - Transient upstream gateway timeouts (`STRIPE_504_GATEWAY_TIMEOUT`).
   - Malformed poison-pill payloads (`SCHEMA_VALIDATION_DLQ`) from an incompatible producer event.
3. Check `list_recent_deploys(service_name="payments-worker")` to verify whether a schema parser change caused the failures.

## Approved Remediation Actions (HITL Required)
- **If poison-pill messages (`SCHEMA_VALIDATION_DLQ`) are confirmed and quarantined:** Propose `purge_dlq` with `queue_name="payments-events-dlq"` and `archive_to_s3=true` (Risk: `high` — destructive queue operation, mandatory human approval).
- **If upstream timeout caused backlog without poison pills:** Propose `scale_replicas` on `payments-worker` to drain backlog faster (Risk: `medium`).
- **Never** purge the DLQ if error logs show `STRIPE_IDEMPOTENCY_CONFLICT` without finance team confirmation; in that case recommend read-only escalation (`action_type="none"`).
