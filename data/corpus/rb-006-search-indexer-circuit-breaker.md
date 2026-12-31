---
slug: rb-006-search-indexer-circuit-breaker
title: "RB-006: Search Indexer Circuit Breaker Trip & Bulk Indexing Failures"
doc_type: runbook
service_name: search-indexer
tags: [search-indexer, elasticsearch, circuit-breaker, memory]
---

# RB-006: Search Indexer Circuit Breaker Trip & Bulk Indexing Failures

## Symptoms & Alert Signatures
- Alert: `SearchIndexFreshnessDegraded` on `search-indexer`.
- Error codes in logs: `ES_CIRCUIT_BREAKER_TRIP`, `HTTP_429_BULK_QUEUE_FULL`.
- Newly published catalog items do not appear in storefront search results for more than 15 minutes.

## Diagnostic Checklist
1. Check `get_service_health(service_name="search-indexer")`.
2. Check `query_error_logs(service_name="search-indexer", level="ERROR")` for `ES_CIRCUIT_BREAKER_TRIP` or `HTTP_429_BULK_QUEUE_FULL`.
3. Check `list_recent_deploys(service_name="search-indexer")`.

## Approved Remediation Actions (HITL Required)
- **If `HTTP_429_BULK_QUEUE_FULL` is caused by too many concurrent indexer workers:** Propose `scale_replicas` DOWN to `replicas=2` to relieve bulk thread pool pressure (Risk: `medium`).
- **If `ES_CIRCUIT_BREAKER_TRIP` is triggered by an Elasticsearch cluster JVM heap issue (no recent deploy, replicas already <= 2):** Do **NOT** mutate `search-indexer`; set `action_type="none"` (Risk: `low`) and escalate to the Data Platform team to inspect cluster heap and shard allocation.
