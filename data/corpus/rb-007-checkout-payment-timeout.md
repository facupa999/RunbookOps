---
slug: rb-007-checkout-payment-timeout
title: "RB-007: Checkout API Upstream Payment Gateway Latency (Read-Only Triage)"
doc_type: runbook
service_name: checkout-api
tags: [checkout-api, stripe, latency, read-only, escalation]
---

# RB-007: Checkout API Upstream Payment Gateway Latency

## Symptoms & Alert Signatures
- Alert: `CheckoutLatencyP95Elevated` on `checkout-api`.
- Error codes in logs: `UPSTREAM_STRIPE_SLOW_RESPONSE`, `GATEWAY_RETRY_ATTEMPT`.
- Error rate remains below 1%, but checkout completion time rises from 600ms to 3200ms.

## Diagnostic Checklist
1. Check `get_service_health(service_name="checkout-api")` — service status is typically `healthy` or `degraded` with normal replica count.
2. Check `query_error_logs(service_name="checkout-api", level="WARN")` for `UPSTREAM_STRIPE_SLOW_RESPONSE`.
3. Confirm via `list_recent_deploys(service_name="checkout-api")` that no deployment happened recently.

## Policy (No Automated Mutation)
- External payment provider latency cannot be fixed by rolling back `checkout-api` or restarting pods.
- Propose `action_type="none"` (Risk: `low`), document the upstream latency correlation in the incident report, and advise the operator to monitor the Stripe Status Page and enable the circuit-breaker banner if p95 exceeds 6000ms.
