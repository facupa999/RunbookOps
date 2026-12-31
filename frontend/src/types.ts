export interface AlertPayload {
  service_name: string;
  alert_name: string;
  severity: "sev1" | "sev2" | "sev3";
  summary: string;
}

export interface IncidentScenario {
  id: string;
  label: string;
  badge: string;
  description: string;
  expectedOutcome: string;
  alert: AlertPayload;
}

export interface DiagnosisOutput {
  root_cause: string;
  confidence: number;
  citations: string[];
  evidence_summary: string;
}

export interface RemediationProposal {
  action_type: "rollback_deploy" | "scale_replicas" | "restart_service" | "purge_dlq" | "none";
  service_name: string;
  parameters: Record<string, unknown>;
  risk_level: "low" | "medium" | "high";
  justification: string;
}

export interface MetricsPayload {
  total_tokens?: number;
  input_tokens?: number;
  output_tokens?: number;
  estimated_cost_usd?: number;
  total_latency_ms?: number;
  llm_provider?: string;
  llm_model?: string;
}

export interface TimelineEntry {
  id: string;
  node: string;
  message: string;
  timestamp: string;
}
