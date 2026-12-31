"""Idempotent seed script for RunbookOps operational sandbox tables & document catalog.

Usage:
    uv run python -m scripts.seed_db
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from backend.app.config import get_settings
from backend.app.rag.corpus import load_corpus

SEED_SERVICES = [
    ("checkout-api", "Core Commerce", "tier-1", "v2.14.3", 4, "degraded"),
    ("payments-worker", "Payments & Billing", "tier-1", "v1.19.0", 3, "degraded"),
    ("auth-gateway", "Platform Security", "tier-1", "v3.4.1", 4, "degraded"),
    ("inventory-service", "Supply & Stock", "tier-2", "v1.8.2", 3, "healthy"),
    ("order-events-consumer", "Fulfillment", "tier-2", "v2.3.0", 3, "healthy"),
    ("search-indexer", "Discovery", "tier-3", "v1.4.5", 2, "healthy"),
]


def build_seed_deployments(now: datetime) -> list[tuple]:
    return [
        # Demo Scenario 1: checkout-api deployed 8 minutes ago -> pool leak regression
        (
            "checkout-api",
            "v2.14.3",
            "v2.14.2",
            "a91f4c2",
            "m.rodriguez",
            "active",
            now - timedelta(minutes=8),
        ),
        (
            "checkout-api",
            "v2.14.2",
            "v2.14.1",
            "81be09d",
            "l.fernandez",
            "rolled_back",
            now - timedelta(days=5),
        ),
        # Demo Scenario 2: auth-gateway has NO recent deploys (12 days ago) -> stale JWKS cache
        (
            "auth-gateway",
            "v3.4.1",
            "v3.4.0",
            "7c2d910",
            "s.patel",
            "active",
            now - timedelta(days=12),
        ),
        # Demo Scenario 3: payments-worker deployed 4 days ago -> upstream poison pill in DLQ
        (
            "payments-worker",
            "v1.19.0",
            "v1.18.4",
            "54fe21a",
            "j.kim",
            "active",
            now - timedelta(days=4),
        ),
        # Healthy baseline services
        (
            "inventory-service",
            "v1.8.2",
            "v1.8.1",
            "3d88ab1",
            "a.silva",
            "active",
            now - timedelta(days=7),
        ),
        (
            "order-events-consumer",
            "v2.3.0",
            "v2.2.9",
            "9f01bc4",
            "c.gomez",
            "active",
            now - timedelta(days=9),
        ),
        (
            "search-indexer",
            "v1.4.5",
            "v1.4.4",
            "2e77de9",
            "d.chen",
            "active",
            now - timedelta(days=15),
        ),
    ]


def build_seed_logs(now: datetime) -> list[tuple]:
    return [
        # Scenario 1: checkout-api ERR_PG_POOL_MAX after v2.14.3 deploy
        (
            "checkout-api",
            "ERROR",
            "ERR_PG_POOL_MAX",
            "AsyncConnectionPool exhausted (20/20 active) in promo_validator.py",
            now - timedelta(minutes=4),
        ),
        (
            "checkout-api",
            "ERROR",
            "PSYCOPG_POOL_TIMEOUT",
            "Timed out waiting for connection from orders_db pool after 5000ms",
            now - timedelta(minutes=3),
        ),
        (
            "checkout-api",
            "ERROR",
            "HTTP_503_UPSTREAM_TIMEOUT",
            "POST /v1/checkout/confirm returned 503 (latency=5120ms, release=v2.14.3)",
            now - timedelta(minutes=2),
        ),
        (
            "checkout-api",
            "WARN",
            "IDLE_IN_TRANSACTION_TIMEOUT",
            "Detected 14 connections idle in transaction > 30s on checkout-api-pod-2",
            now - timedelta(minutes=1),
        ),
        # Scenario 2: auth-gateway stale JWKS keyset
        (
            "auth-gateway",
            "ERROR",
            "KID_NOT_FOUND_IN_KEYSET",
            "JWT verification failed: kid='key-2026-q4' not found in cached JWKS (age=4h12m)",
            now - timedelta(minutes=5),
        ),
        (
            "auth-gateway",
            "ERROR",
            "JWT_JWKS_STALE_KEY",
            "HTTP 401 spike (94% failure rate) on /v1/verify after IdP key rotation",
            now - timedelta(minutes=2),
        ),
        # Scenario 3: payments-worker SQS DLQ poison pill
        (
            "payments-worker",
            "ERROR",
            "SCHEMA_VALIDATION_DLQ",
            "Pydantic ValidationError: currency_code received null for trial invoice #inv_9912",
            now - timedelta(minutes=12),
        ),
        (
            "payments-worker",
            "ERROR",
            "SQS_VISIBILITY_TIMEOUT_EXCEEDED",
            "Message moved to payments-events-dlq after 5 failed receives (depth=842)",
            now - timedelta(minutes=6),
        ),
        # Healthy baseline info logs
        (
            "inventory-service",
            "INFO",
            None,
            "Redis cache hit ratio 98.4%, memory usage 42%",
            now - timedelta(minutes=5),
        ),
        (
            "search-indexer",
            "INFO",
            None,
            "Bulk index batch completed in 140ms (250 docs)",
            now - timedelta(minutes=5),
        ),
    ]


async def seed_database(
    database_url: str, corpus_dir: Path = Path("data/corpus")
) -> dict[str, int]:
    now = datetime.now(UTC)
    corpus_docs = load_corpus(corpus_dir)
    deployments = build_seed_deployments(now)
    logs = build_seed_logs(now)

    async with await psycopg.AsyncConnection.connect(database_url) as conn:
        async with conn.cursor() as cur:
            # 1. Upsert documents catalog
            for doc in corpus_docs:
                await cur.execute(
                    """
                    INSERT INTO documents (slug, title, doc_type, service_name, metadata)
                    VALUES (%s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (slug) DO UPDATE SET
                        title = EXCLUDED.title,
                        doc_type = EXCLUDED.doc_type,
                        service_name = EXCLUDED.service_name,
                        metadata = EXCLUDED.metadata
                    """,
                    (doc.slug, doc.title, doc.doc_type, doc.service_name, json.dumps(doc.metadata)),
                )

            # 2. Upsert services
            for svc in SEED_SERVICES:
                await cur.execute(
                    """
                    INSERT INTO services (
                        name, owner_team, tier, current_version, replicas, status
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (name) DO UPDATE SET
                        owner_team = EXCLUDED.owner_team,
                        tier = EXCLUDED.tier,
                        current_version = EXCLUDED.current_version,
                        replicas = EXCLUDED.replicas,
                        status = EXCLUDED.status,
                        updated_at = now()
                    """,
                    svc,
                )

            # 3. Reset & seed sandbox deployments and logs for deterministic demo state
            await cur.execute("DELETE FROM deployments")
            await cur.executemany(
                """
                INSERT INTO deployments (
                    service_name, version, previous_version, commit_sha, author, status, deployed_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                deployments,
            )

            await cur.execute("DELETE FROM service_logs")
            await cur.executemany(
                """
                INSERT INTO service_logs (service_name, level, error_code, message, logged_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                logs,
            )

        await conn.commit()

    return {
        "documents": len(corpus_docs),
        "services": len(SEED_SERVICES),
        "deployments": len(deployments),
        "service_logs": len(logs),
    }


def main() -> None:
    settings = get_settings()
    # psycopg's async mode does not support Windows' default ProactorEventLoop.
    counts = asyncio.run(
        seed_database(settings.database_url), loop_factory=asyncio.SelectorEventLoop
    )
    print(f"Seeded RunbookOps database successfully: {counts}")


if __name__ == "__main__":
    main()
