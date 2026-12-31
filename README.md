# RunbookOps

An incident triage agent. It reads an alert, searches runbooks, checks telemetry through an MCP server, proposes one remediation, and waits for a person to approve it before anything changes.

This is a portfolio project. The services, deploys and logs it works on are rows in a PostgreSQL sandbox, and it has never been deployed.

![The approval card: root cause, cited runbooks, and a rollback of checkout-api to v2.14.2](docs/screenshots/3-approval.png)

**Stack:** FastAPI (async, SSE) · LangGraph · PostgreSQL 16 + pgvector · MCP server over Streamable HTTP · FlashRank · Langfuse · React

---

## Verified, simulated, pending

Except for the CI run, everything marked as verified was run on 2026-12-30 and 2026-12-31 on one laptop (Ryzen 7 5825U, integrated graphics, Windows 11, Docker Desktop).

### Verified

| What | Evidence |
| :--- | :--- |
| Alert → diagnosis → approval → remediation → audit log, across the API, the MCP server and PostgreSQL | [`tests/integration/`](tests/integration), and one run in the UI with a local LLM ([screenshots](docs/screenshots)) |
| An approval covers only the exact action that the operator was shown, works once, and survives an API restart | [`test_incident_flow.py`](tests/integration/test_incident_flow.py) |
| Neither service starts without an approval secret, or with the public one outside `local`/`test` | [`test_approval_secret.py`](tests/test_approval_secret.py) |
| Lint and every automated test, including the ones that need PostgreSQL, on GitHub Actions | [`ci.yml`](.github/workflows/ci.yml) |
| Retrieval quality with real embeddings and PostgreSQL | [Retrieval](#retrieval-60-queries) |
| What the agent proposes and when it stops, with a real LLM | [Agent](#agent-20-alerts) |

### Simulated

- **The infrastructure.** `execute_remediation` updates a row in the `services` table. No deploy is rolled back, no queue is purged and nothing is archived to S3.
- **The LLM and the embeddings in the automated tests.** Tests use stubs, so they need no API key and always give the same result.
- **The ablation that runs in CI.** It uses hashed character trigrams and BM25 in memory. It catches regressions in the fusion code; its numbers say nothing about the real system.

### Pending

- **There is no authentication.** Anyone who can reach the API can approve a proposal, and CORS is open. The read-only MCP tools are open too. With a private secret, the approval token stops callers that skip the API; it does not identify who approved.
- **The local setup is for a network you trust.** Docker Compose publishes its ports on every network interface, and the default passwords and approval secret are public.
- **Hybrid search does not improve on vector search yet.** The reason is [below](#retrieval-60-queries).
- **The agent does not choose its tools.** The graph always calls the same three read-only tools. The LLM only writes the diagnosis and the proposal.
- **The gate trusts the risk level that the LLM writes.** A change labelled `low` would skip the gate. It would not be executed, but the report would call the incident read-only. It did not happen in the 20 alerts.
- **The audit log is an ordinary table.** It records executed remediations. Rejections stay in the LangGraph checkpoint.
- **Not run yet:** the Gemini, OpenAI and Anthropic providers, the Render blueprint (it does not apply migrations or load data), and connecting Cursor or Claude Desktop to the MCP server.
- **The LLM faithfulness judge** in `evals/metrics.py` has only run against a stub.
- **The UI has no automated tests.** Its flow, from the alert to the final report, was only checked by running it.

---

## Results

### Retrieval (60 queries)

Live run of [`evals/run_ablation.py`](evals/run_ablation.py) on 2026-12-30: `nomic-embed-text-v1.5` in LM Studio, PostgreSQL 16 + pgvector in Docker, FlashRank `ms-marco-MiniLM-L-12-v2` on CPU. Raw output: [`ablation_live.json`](evals/results/ablation_live.json).

| Strategy | Right document first | Recall@5 | MRR@5 | Latency p50 / p95 |
| :--- | :---: | :---: | :---: | :---: |
| Vector only | 54/60 | 95.8% | 0.939 | 72 / 88 ms |
| Full text only | 25/60 | 35.8% | 0.417 | 1 / 2 ms |
| Hybrid (RRF) | 54/60 | 95.8% | 0.939 | 81 / 113 ms |
| **Hybrid + reranker** | **59/60** | **96.7%** | **0.992** | 715 / 1016 ms |

- **The reranker is what helps.** It puts the right document first in 5 more queries, and makes each search about nine times slower.
- **Hybrid search changes nothing here.** PostgreSQL's `websearch_to_tsquery` requires every word of the query, so 35 of the 60 queries match no text at all, and the fusion is left with the vector results.
- **The set is small and easy.** It has 15 documents (44 chunks), so 5 results already cover a good part of the corpus. The documents and the queries were written for this project, and there is no held-out test set.
- **The HNSW index is not used** at this size: PostgreSQL prefers a sequential scan.

### Agent (20 alerts)

Live run of [`evals/run_agentic.py`](evals/run_agentic.py) on 2026-12-30: `prism-ml/bonsai-27b` (27B parameters, 1-bit weights) in LM Studio, one run per alert. No proposal was approved. Raw output: [`agentic_live.json`](evals/results/agentic_live.json).

| | All 20 alerts | The 7 that match the sandbox |
| :--- | :---: | :---: |
| Stopped for approval when it should | 15/15 | 7/7 |
| Did not stop when it should not | 4/5 | none of this kind |
| Proposed the expected action | 16/20 | 7/7 |
| The proposed change had every parameter it needs | 15/16 | 7/7 |
| Cited only documents it had retrieved | 20/20 | 7/7 |

- **The other 13 alerts do not match the sandbox.** They describe something that its telemetry does not show, or contradicts. They were separated before the first run.
- **The 4 wrong proposals** (AGT-08, 11, 12 and 13) are among those 13. In AGT-11 the alert says "do not purge" and the LLM proposed a purge. The approval step is what stops it.
- **One proposal could not be executed as written.** AGT-06 named a parameter `target_replicas` instead of `replicas`, and the MCP server refuses that.
- **The confidence that the LLM states is not a signal.** It was 0.85 or higher in all 20 alerts, including the 4 wrong ones, so the retry for low confidence never ran.
- **7/7 checks the whole path, not reasoning.** The prompt already contains the rule for the three demo scenarios.
- **Tool choice is not measured,** because the graph always calls the same three tools.
- **It is slow on this laptop:** 5.6 minutes per alert (median).

---

## How an approval works

1. The graph stops at LangGraph's `interrupt()`. Its state is saved in PostgreSQL, so the decision can arrive after a restart.
2. The decision carries the id of the proposal on screen. If the incident was triaged again and a newer proposal is waiting, the API refuses it.
3. When the operator approves, the API signs a token with HMAC-SHA256. The signature covers the approval id, the thread, the service, the action and the exact parameters, and it expires in 10 minutes.
4. The MCP server checks the signature by itself. Changing the target version, for example, invalidates the token.
5. It then marks the approval as used, applies the change and writes the audit log in one transaction. A second attempt with the same token is refused, even if both arrive at once.

The row that the run in the [screenshots](docs/screenshots) left in `remediation_audit_log` (some columns):

```json
{
  "service_name": "checkout-api",
  "action_type": "rollback_deploy",
  "parameters": {"target_version": "v2.14.2"},
  "decision": "approved",
  "result": {"message": "Rolled back checkout-api from v2.14.3 to v2.14.2."}
}
```

```mermaid
stateDiagram-v2
    [*] --> triage_alert
    triage_alert --> hybrid_retrieve
    hybrid_retrieve --> mcp_investigate
    mcp_investigate --> diagnose_and_plan

    diagnose_and_plan --> hybrid_retrieve : confidence under 0.6 (one retry)
    diagnose_and_plan --> human_approval_gate : medium or high risk
    diagnose_and_plan --> final_report : no action, or low risk

    human_approval_gate --> execute_remediation : approved or edited
    human_approval_gate --> final_report : rejected

    execute_remediation --> final_report
    final_report --> [*]
```

## Architecture

```mermaid
flowchart TB
    UI["React UI (:3000)"] -->|"POST /api/v1/incidents/triage (SSE)"| API["FastAPI (:8000)"]
    UI -->|"POST /api/v1/incidents/:id/resume"| API

    API --> Graph["LangGraph"]
    Graph <-->|"checkpoints"| PG[("PostgreSQL 16 + pgvector")]
    Graph -->|"vector + full text + reranker"| PG
    Graph -->|"Streamable HTTP"| MCP["MCP server (:8001/mcp)"]
    MCP <-->|"sandbox telemetry, audit log"| PG
    Graph -->|"structured output"| LLM["LLM (LM Studio, Gemini, OpenAI or Anthropic)"]
    Graph -->|"traces, tokens, cost"| LF["Langfuse (:3001)"]
```

The MCP server exposes five tools: `get_service_health`, `list_recent_deploys`, `query_error_logs`, `search_runbooks` (full text only) and `execute_remediation`, which needs an approval token.

---

## Run it

You need Docker, [uv](https://docs.astral.sh/uv/) and either [LM Studio](https://lmstudio.ai) or a Gemini API key.

```bash
cp .env.example .env
```

Then edit `.env`:

- **LM Studio (tested):** set `LLM_PROVIDER=lmstudio`, `EMBEDDING_PROVIDER=lmstudio` and `LMSTUDIO_LLM_MODEL` to the id of your chat model. Load that model and `text-embedding-nomic-embed-text-v1.5`, and start the server on port 1234. For a reasoning model on slow hardware, also set `LMSTUDIO_REASONING_EFFORT=none`.
- **Gemini (not tested yet):** set `GEMINI_API_KEY`.

```bash
docker compose up --build -d
uv sync
uv run python -m scripts.seed_db         # sandbox services, deploys and logs
uv run python -m scripts.ingest_corpus   # chunks and embeds the 15 documents
```

- UI: `http://localhost:3000`
- API docs: `http://localhost:8000/docs`
- Langfuse: `http://localhost:3001` (`admin@runbookops.local` / `runbookops-dev-password`)

The sandbox timestamps are relative to the moment you seed it, so run `seed_db` again before a demo.

## Test it

```bash
uv run ruff check .
uv run pytest      # integration tests are skipped without TEST_DATABASE_URL
```

With the stack running, include the integration tests. Each one creates its own database and drops it afterwards:

```bash
TEST_DATABASE_URL=postgresql://runbookops:runbookops_dev@localhost:5432/runbookops uv run pytest
```

In PowerShell, set the variable first: `$env:TEST_DATABASE_URL = "postgresql://..."`.

To repeat the measurements:

```bash
uv run python -m evals.run_ablation --live   # about a minute
uv run python -m evals.run_agentic           # 20 LLM calls (2 hours here); re-seeds the sandbox each time
```
