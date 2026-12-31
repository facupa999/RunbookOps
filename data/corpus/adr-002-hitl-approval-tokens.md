---
slug: adr-002-hitl-approval-tokens
title: "ADR-002: Defense-in-Depth HITL Approval Gate for Mutative MCP Tools"
doc_type: adr
service_name: platform-global
tags: [adr, security, hitl, mcp, langgraph]
---

# ADR-002: Defense-in-Depth HITL Approval Gate for Mutative MCP Tools

## Context
Allowing an autonomous LLM agent to invoke production remediation tools (`rollback_deploy`, `scale_replicas`, `restart_service`, `purge_dlq`) directly creates unacceptable blast radius from prompt injection or hallucinated parameters.

## Decision
1. Enforce a LangGraph `interrupt()` node (`human_approval_gate`) persisted via `AsyncPostgresSaver` before any `medium` or `high` risk action.
2. Upon explicit human approval (`Command(resume=...)`), the backend mints a short-lived, single-use, HMAC-signed `approval_token` that covers the approval id, `thread_id`, `service_name`, `action_type` and the exact `parameters` the operator saw.
3. The MCP server's `execute_remediation` tool independently verifies the HMAC signature, then redeems the approval id, mutates database state and writes the entry to `remediation_audit_log` in one transaction, so a token cannot be replayed.
