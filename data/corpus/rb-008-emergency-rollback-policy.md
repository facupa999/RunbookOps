---
slug: rb-008-emergency-rollback-policy
title: "RB-008: Production Rollback & Safe Remediation Policy"
doc_type: runbook
service_name: platform-global
tags: [policy, rollback, hitl, safety, tier-1]
---

# RB-008: Production Rollback & Safe Remediation Policy

## Mandatory Human-in-the-Loop Rules
All mutative actions on `tier-1` and `tier-2` services MUST pause for explicit human approval before execution:
1. `rollback_deploy`: Risk level `high`. Always specify exact `target_version` matching the `previous_version` of the active deployment. Never rollback across breaking database schema migrations without verifying backward compatibility.
2. `purge_dlq`: Risk level `high`. Requires confirmation that messages are either poison pills or archived to S3 before purging.
3. `scale_replicas`: Risk level `medium`. Minimum 2 replicas for `tier-1` services, maximum 10 replicas without FinOps approval.
4. `restart_service`: Risk level `medium`. Always pass `rolling=true` to avoid zero-capacity downtime.

## When to Take No Action (`action_type="none"`)
- External third-party outages (Stripe, AWS regional degradation) where local mutations cause unnecessary churn.
- Informational or low-severity alerts where logs show zero active `ERROR` or `FATAL` entries.
