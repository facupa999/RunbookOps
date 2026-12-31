---
slug: pm-002-payments-dlq-poison-pill
title: "PM-002: Postmortem — Payments Worker SQS DLQ Saturation from Schema Drift"
doc_type: postmortem
service_name: payments-worker
tags: [postmortem, payments-worker, sqs, dlq, schema-drift]
---

# PM-002: Payments Worker SQS DLQ Saturation from Schema Drift

## Incident Summary
- **Severity:** SEV-2 (Duration: 41 minutes)
- **Impact:** 1,420 webhook events landed in `payments-events-dlq` with `SCHEMA_VALIDATION_DLQ`.

## Root Cause
An upstream billing webhook producer started emitting `currency_code: null` for zero-dollar trial invoices. `payments-worker` rejected the payload via Pydantic strict validation, retried 5 times until `SQS_VISIBILITY_TIMEOUT_EXCEEDED`, and moved the messages to the DLQ.

## Resolution & Lessons Learned
- Poison-pill messages were archived to S3 (`s3://runbookops-dlq-archive/payments/`) and purged via `purge_dlq` after confirming zero real payment charges were affected.
- **Key Lesson:** Always verify via `query_error_logs` whether errors are `SCHEMA_VALIDATION_DLQ` (safe to archive & purge) versus `STRIPE_IDEMPOTENCY_CONFLICT` (never purge automatically).
