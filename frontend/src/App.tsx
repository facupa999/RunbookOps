import { useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Play,
  ShieldAlert,
  Terminal,
  XCircle,
} from "lucide-react";
import { PRELOADED_SCENARIOS } from "./scenarios";
import {
  DiagnosisOutput,
  IncidentScenario,
  MetricsPayload,
  RemediationProposal,
  TimelineEntry,
} from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";

type RunStatus = "idle" | "streaming" | "awaiting_approval" | "completed" | "error";

export default function App() {
  const [selected, setSelected] = useState<IncidentScenario>(PRELOADED_SCENARIOS[0]);
  const [status, setStatus] = useState<RunStatus>("idle");
  const [threadId, setThreadId] = useState<string | null>(null);
  const [approvalId, setApprovalId] = useState<string | null>(null);
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [diagnosis, setDiagnosis] = useState<DiagnosisOutput | null>(null);
  const [proposal, setProposal] = useState<RemediationProposal | null>(null);
  const [finalSummary, setFinalSummary] = useState<string | null>(null);
  const [traceUrl, setTraceUrl] = useState<string | null>(null);
  const [metrics, setMetrics] = useState<MetricsPayload>({});
  const [approverNote, setApproverNote] = useState("Verified evidence in runbook and telemetry.");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const pushTimeline = (node: string, message: string) => {
    setTimeline((prev) => [
      ...prev,
      {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        node,
        message,
        timestamp: new Date().toLocaleTimeString(),
      },
    ]);
  };

  async function consumeSSE(url: string, body: unknown) {
    setStatus("streaming");
    setErrorMsg(null);

    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });

    if (!response.ok || !response.body) {
      const txt = await response.text();
      throw new Error(`API error (${response.status}): ${txt}`);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // SSE allows both line endings, and the API sends \r\n.
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() || "";

      for (const frame of frames) {
        let eventName = "message";
        let dataLine = "";
        for (const line of frame.split("\n")) {
          if (line.startsWith("event:")) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLine += line.slice(5).trim();
          }
        }
        if (!dataLine) continue;
        const payload = JSON.parse(dataLine);

        if (eventName === "started") {
          setThreadId(payload.thread_id);
          pushTimeline("system", `Started LangGraph thread ${payload.thread_id}`);
        } else if (eventName === "node_update") {
          const out = payload.output || {};
          if (out.trace_url) setTraceUrl(out.trace_url);
          if (out.metrics) setMetrics(out.metrics);
          if (out.diagnosis) setDiagnosis(out.diagnosis);
          if (out.proposed_action) setProposal(out.proposed_action);
          const evList: string[] = out.events || [];
          const latest = evList[evList.length - 1] || `Completed node ${payload.node}`;
          pushTimeline(payload.node, latest);
        } else if (eventName === "approval_required") {
          if (payload.trace_url) setTraceUrl(payload.trace_url);
          if (payload.metrics) setMetrics(payload.metrics);
          if (payload.diagnosis) setDiagnosis(payload.diagnosis);
          if (payload.proposed_action) setProposal(payload.proposed_action);
          setApprovalId(payload.approval_id);
          setStatus("awaiting_approval");
          pushTimeline(
            "human_approval_gate",
            `Graph paused at interrupt() — awaiting human decision for ${payload.proposed_action?.action_type}`
          );
        } else if (eventName === "completed") {
          if (payload.trace_url) setTraceUrl(payload.trace_url);
          if (payload.metrics) setMetrics(payload.metrics);
          if (payload.diagnosis) setDiagnosis(payload.diagnosis);
          if (payload.proposed_action) setProposal(payload.proposed_action);
          setFinalSummary(payload.final_summary || "Incident triage finished.");
          setStatus("completed");
          pushTimeline("completed", "Workflow completed and checkpoint persisted.");
        } else if (eventName === "error") {
          setErrorMsg(payload.detail || "Unknown agent error");
          setStatus("error");
        }
      }
    }
  }

  async function handleStartTriage() {
    setTimeline([]);
    setDiagnosis(null);
    setProposal(null);
    setFinalSummary(null);
    setTraceUrl(null);
    setMetrics({});
    setThreadId(null);
    setApprovalId(null);

    try {
      await consumeSSE(`${API_BASE}/api/v1/incidents/triage`, {
        alert: selected.alert,
      });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
      setStatus("error");
    }
  }

  async function handleDecision(decision: "approved" | "rejected") {
    if (!threadId) return;
    try {
      await consumeSSE(`${API_BASE}/api/v1/incidents/${threadId}/resume`, {
        approval_id: approvalId,
        decision,
        approver_note: approverNote,
      });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
      setStatus("error");
    }
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/70 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
              <Activity className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-lg font-semibold tracking-tight">RunbookOps</h1>
              <p className="text-xs text-slate-400">
                Hybrid RAG (pgvector + full-text search + FlashRank) · LangGraph HITL · MCP Server · Langfuse
              </p>
            </div>
          </div>

          {traceUrl && (
            <a
              href={traceUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
            >
              Open Trace in Langfuse
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          )}
        </div>
      </header>

      <main className="mx-auto grid max-w-6xl gap-6 px-6 py-6 lg:grid-cols-12">
        {/* Left column: Scenarios */}
        <section className="space-y-4 lg:col-span-5">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
              1-Click Incident Scenarios
            </h2>
            <span className="text-xs text-slate-500">PostgreSQL Sandbox</span>
          </div>

          <div className="space-y-3">
            {PRELOADED_SCENARIOS.map((sc) => {
              const active = sc.id === selected.id;
              return (
                <button
                  key={sc.id}
                  onClick={() => setSelected(sc)}
                  disabled={status === "streaming"}
                  className={`w-full rounded-xl border p-4 text-left transition ${
                    active
                      ? "border-emerald-500/70 bg-slate-900 shadow-lg shadow-emerald-950/30"
                      : "border-slate-800 bg-slate-900/40 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-slate-100">{sc.label}</span>
                    <span className="rounded-full bg-slate-800 px-2.5 py-0.5 text-[11px] font-medium text-amber-300">
                      {sc.badge}
                    </span>
                  </div>
                  <p className="mt-1.5 text-xs text-slate-400">{sc.description}</p>
                  <p className="mt-2 text-[11px] text-emerald-400/90">{sc.expectedOutcome}</p>
                </button>
              );
            })}
          </div>

          <button
            onClick={handleStartTriage}
            disabled={status === "streaming"}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-500 px-4 py-3 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Play className="h-4 w-4" />
            {status === "streaming" ? "Running Agent Triage..." : "Trigger Incident Triage (SSE)"}
          </button>

          {/* Metrics Strip */}
          {metrics.total_latency_ms !== undefined && (
            <div className="grid grid-cols-3 gap-2 rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-center">
              <div>
                <div className="text-[11px] text-slate-400">Latency</div>
                <div className="text-sm font-semibold text-slate-100">
                  {metrics.total_latency_ms.toFixed(0)} ms
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-400">Tokens</div>
                <div className="text-sm font-semibold text-slate-100">
                  {metrics.total_tokens ?? 0}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-400">Est. Cost</div>
                <div className="text-sm font-semibold text-emerald-400">
                  ${(metrics.estimated_cost_usd ?? 0).toFixed(5)}
                </div>
              </div>
            </div>
          )}
        </section>

        {/* Right column: Live SSE Stream, HITL Gate & Final Report */}
        <section className="space-y-4 lg:col-span-7">
          {errorMsg && (
            <div className="rounded-xl border border-rose-500/50 bg-rose-950/40 p-4 text-sm text-rose-200">
              <div className="flex items-center gap-2 font-semibold">
                <AlertTriangle className="h-4 w-4" /> Execution Error
              </div>
              <p className="mt-1 font-mono text-xs">{errorMsg}</p>
            </div>
          )}

          {/* HITL Approval Card */}
          {status === "awaiting_approval" && proposal && diagnosis && (
            <div className="rounded-xl border-2 border-amber-500/70 bg-amber-950/20 p-5">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-amber-300">
                  <ShieldAlert className="h-5 w-5" />
                  <h3 className="font-semibold">Human-in-the-Loop Approval Required</h3>
                </div>
                <span className="rounded-full bg-amber-500/20 px-2.5 py-0.5 text-xs font-semibold uppercase text-amber-300">
                  Risk: {proposal.risk_level}
                </span>
              </div>

              <div className="mt-3 space-y-2 text-sm">
                <p className="text-slate-200">
                  <strong className="text-slate-400">Root Cause:</strong> {diagnosis.root_cause} (
                  {(diagnosis.confidence * 100).toFixed(0)}% confidence)
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {diagnosis.citations.map((c) => (
                    <span
                      key={c}
                      className="rounded bg-slate-800 px-2 py-0.5 font-mono text-xs text-emerald-300"
                    >
                      {c}
                    </span>
                  ))}
                </div>
                <div className="rounded-lg bg-slate-950/80 p-3 font-mono text-xs text-amber-200">
                  <div>
                    action: <strong>{proposal.action_type}</strong> on{" "}
                    <strong>{proposal.service_name}</strong>
                  </div>
                  <div className="mt-1 text-slate-300">
                    params: {JSON.stringify(proposal.parameters)}
                  </div>
                </div>
              </div>

              <div className="mt-4 space-y-3">
                <input
                  type="text"
                  value={approverNote}
                  onChange={(e) => setApproverNote(e.target.value)}
                  placeholder="Approver audit note..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
                />
                <div className="flex gap-3">
                  <button
                    onClick={() => handleDecision("approved")}
                    className="flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400"
                  >
                    <CheckCircle2 className="h-4 w-4" />
                    Approve & Execute via MCP
                  </button>
                  <button
                    onClick={() => handleDecision("rejected")}
                    className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-rose-500/60 bg-rose-500/10 px-4 py-2 text-xs font-semibold text-rose-300 hover:bg-rose-500/20"
                  >
                    <XCircle className="h-4 w-4" />
                    Reject Action
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* Final Report */}
          {finalSummary && (
            <div className="rounded-xl border border-emerald-500/40 bg-emerald-950/20 p-5">
              <div className="flex items-center gap-2 text-sm font-semibold text-emerald-300">
                <CheckCircle2 className="h-4 w-4" /> Final Incident Report
              </div>
              <pre className="mt-2 whitespace-pre-wrap font-sans text-xs leading-relaxed text-slate-200">
                {finalSummary}
              </pre>
            </div>
          )}

          {/* Live SSE Timeline */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-200">
                <Terminal className="h-4 w-4 text-emerald-400" />
                Live LangGraph Execution Stream (SSE)
              </div>
              {threadId && (
                <span className="font-mono text-[11px] text-slate-500">{threadId}</span>
              )}
            </div>

            {timeline.length === 0 ? (
              <p className="mt-4 text-xs text-slate-500">
                Select an incident scenario on the left and click{" "}
                <strong>Trigger Incident Triage</strong> to watch Hybrid Search, MCP telemetry
                calls, and LangGraph HITL checkpoints stream live.
              </p>
            ) : (
              <ol className="mt-4 space-y-2.5">
                {timeline.map((item) => (
                  <li
                    key={item.id}
                    className="flex items-start gap-3 rounded-lg border border-slate-800/80 bg-slate-950/60 p-3 text-xs"
                  >
                    <span className="shrink-0 rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-emerald-300">
                      {item.node}
                    </span>
                    <span className="flex-1 text-slate-200">{item.message}</span>
                    <span className="shrink-0 font-mono text-[10px] text-slate-500">
                      {item.timestamp}
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </div>
        </section>
      </main>
    </div>
  );
}
