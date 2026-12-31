---
slug: pm-001-checkout-v211-pool-leak
title: "PM-001: Postmortem — Checkout API v2.11.0 Connection Leak Outage"
doc_type: postmortem
service_name: checkout-api
tags: [postmortem, checkout-api, connection-leak, rollback, psycopg]
---

# PM-001: Checkout API v2.11.0 Connection Leak Outage

## Incident Summary
- **Severity:** SEV-1 (Duration: 22 minutes)
- **Impact:** 38% of checkout requests returned HTTP 503 (`ERR_PG_POOL_MAX`).

## Root Cause
Release `v2.11.0` introduced a promo-code validation helper that acquired a raw connection from `AsyncConnectionPool` without an `async with` block when raising `PromoExpiredError`. Under normal traffic, all 20 connections per pod leaked within 7 minutes after deploy.

## Resolution & Lessons Learned
- Executing `rollback_deploy` to `v2.10.9` restored 100% availability within 45 seconds.
- **Key Lesson:** Whenever `ERR_PG_POOL_MAX` spikes within 30–60 minutes of a `checkout-api` release, immediately verify `list_recent_deploys` and prioritize `rollback_deploy` over scaling replicas, since scaling only delays saturation by a few minutes.
