import { IncidentScenario } from "./types";

export const PRELOADED_SCENARIOS: IncidentScenario[] = [
  {
    id: "checkout-503",
    label: "Checkout API 503 Spike",
    badge: "SEV-1 · HITL Rollback",
    description:
      "ERR_PG_POOL_MAX & HTTP 503 spike 8 minutes after release v2.14.3 went live.",
    expectedOutcome: "Pauses at interrupt() proposing rollback_deploy → v2.14.2",
    alert: {
      service_name: "checkout-api",
      alert_name: "HighErrorRate503",
      severity: "sev1",
      summary:
        "Checkout API returning 503 (ERR_PG_POOL_MAX, PSYCOPG_POOL_TIMEOUT) with p99 latency > 5000ms after recent deploy.",
    },
  },
  {
    id: "auth-jwks-401",
    label: "Auth Gateway 401 Storm",
    badge: "SEV-1 · HITL Restart",
    description:
      "94% of tokens rejected with KID_NOT_FOUND_IN_KEYSET after scheduled IdP key rotation.",
    expectedOutcome: "Pauses at interrupt() proposing rolling restart_service (no rollback)",
    alert: {
      service_name: "auth-gateway",
      alert_name: "Auth401Spike",
      severity: "sev1",
      summary:
        "Sudden HTTP 401 storm across API endpoints with JWT_JWKS_STALE_KEY and KID_NOT_FOUND_IN_KEYSET.",
    },
  },
  {
    id: "payments-dlq",
    label: "Payments Worker DLQ Poison Pill",
    badge: "SEV-2 · HITL Purge DLQ",
    description:
      "842 messages stuck in payments-events-dlq with SCHEMA_VALIDATION_DLQ on null currency_code.",
    expectedOutcome: "Pauses at interrupt() proposing purge_dlq with archive_to_s3=true",
    alert: {
      service_name: "payments-worker",
      alert_name: "SQSDLQDepthHigh",
      severity: "sev2",
      summary:
        "SQS_VISIBILITY_TIMEOUT_EXCEEDED and SCHEMA_VALIDATION_DLQ errors piling up in payments-events-dlq.",
    },
  },
  {
    id: "stripe-latency",
    label: "Checkout Upstream Stripe Latency",
    badge: "SEV-2 · Read-Only Triage",
    description:
      "p95 latency rose to 3200ms due to UPSTREAM_STRIPE_SLOW_RESPONSE with <1% error rate.",
    expectedOutcome: "Completes read-only without HITL interrupt (policy RB-007)",
    alert: {
      service_name: "checkout-api",
      alert_name: "CheckoutLatencyP95Elevated",
      severity: "sev2",
      summary:
        "Checkout latency elevated to 3200ms with UPSTREAM_STRIPE_SLOW_RESPONSE warnings and error rate under 1%.",
    },
  },
];
