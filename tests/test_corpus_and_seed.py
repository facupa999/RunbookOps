from datetime import UTC, datetime

from backend.app.config import Settings
from backend.app.rag.corpus import load_corpus
from scripts.seed_db import SEED_SERVICES, build_seed_deployments, build_seed_logs


def test_corpus_loads_all_15_documents_with_valid_types():
    docs = load_corpus("data/corpus")
    assert len(docs) == 15

    doc_types = {doc.doc_type for doc in docs}
    assert doc_types == {"runbook", "postmortem", "adr", "service_catalog"}

    slugs = {doc.slug for doc in docs}
    assert "rb-001-checkout-pg-pool" in slugs
    assert "rb-004-auth-jwks-stale" in slugs
    assert "rb-002-payments-dlq-backlog" in slugs
    assert "sc-001-service-catalog" in slugs


def test_seed_data_referential_integrity():
    now = datetime.now(UTC)
    service_names = {svc[0] for svc in SEED_SERVICES}
    assert len(service_names) == 6

    deployments = build_seed_deployments(now)
    logs = build_seed_logs(now)

    for deploy in deployments:
        assert deploy[0] in service_names
    for log in logs:
        assert log[0] in service_names

    error_codes = {log[2] for log in logs if log[2] is not None}
    assert {"ERR_PG_POOL_MAX", "KID_NOT_FOUND_IN_KEYSET", "SCHEMA_VALIDATION_DLQ"}.issubset(
        error_codes
    )


def test_settings_support_gemini_and_lmstudio():
    gemini_cfg = Settings(
        llm_provider="gemini",
        embedding_provider="gemini",
        embedding_dim=768,
    )
    assert gemini_cfg.llm_provider == "gemini"
    assert gemini_cfg.embedding_dim == 768

    lm_cfg = Settings(
        llm_provider="lmstudio",
        embedding_provider="lmstudio",
        lmstudio_base_url="http://localhost:1234/v1",
        embedding_dim=768,
    )
    assert lm_cfg.llm_provider == "lmstudio"
    assert lm_cfg.embedding_provider == "lmstudio"
