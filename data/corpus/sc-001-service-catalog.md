---
slug: sc-001-service-catalog
title: "SC-001: Production Microservices Catalog & Ownership Matrix"
doc_type: service_catalog
service_name: platform-global
tags: [catalog, ownership, tier-1, sla, architecture]
---

# SC-001: Production Microservices Catalog

| Service | Tier | Owner Team | Primary Datastore / Queue | SLA Target |
| :--- | :--- | :--- | :--- | :--- |
| `checkout-api` | `tier-1` | Core Commerce | PostgreSQL (`orders_db`), Stripe API | 99.95% |
| `payments-worker` | `tier-1` | Payments & Billing | AWS SQS (`payments-events-dlq`), PostgreSQL | 99.95% |
| `auth-gateway` | `tier-1` | Platform Security | In-memory JWKS cache, IdP OIDC | 99.99% |
| `inventory-service` | `tier-2` | Supply & Stock | Redis Cluster, PostgreSQL | 99.9% |
| `order-events-consumer` | `tier-2` | Fulfillment | Kafka / SQS, PostgreSQL (`orders_db`) | 99.9% |
| `search-indexer` | `tier-3` | Discovery | Elasticsearch, Catalog Events | 99.5% |

## Escalation Contacts
- **Core Commerce:** `#oncall-commerce` (PagerDuty: `PD-COMMERCE`)
- **Payments & Billing:** `#oncall-payments` (PagerDuty: `PD-PAYMENTS`)
- **Platform Security:** `#oncall-sec` (PagerDuty: `PD-SEC`)
- **Data Platform:** `#oncall-data` (PagerDuty: `PD-DATA`)
