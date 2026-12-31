-- RunbookOps Initial Database Schema
-- Extensions
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Technical Knowledge Base (Runbooks, Postmortems, ADRs, Service Catalog)
CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slug TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    doc_type TEXT NOT NULL CHECK (doc_type IN ('runbook', 'postmortem', 'adr', 'service_catalog')),
    service_name TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. Chunked Content with HNSW Vector Index + GIN Full-Text Search
CREATE TABLE IF NOT EXISTS document_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INT NOT NULL,
    content TEXT NOT NULL,
    token_count INT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding vector(768) NOT NULL,
    content_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_chunks_embedding_hnsw
    ON document_chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE INDEX IF NOT EXISTS idx_chunks_tsv_gin
    ON document_chunks USING gin (content_tsv);

CREATE INDEX IF NOT EXISTS idx_chunks_doc_id
    ON document_chunks (document_id);

-- 3. Operational Sandbox Tables (Consumed & Mutated by MCP Server)
CREATE TABLE IF NOT EXISTS services (
    name TEXT PRIMARY KEY,
    owner_team TEXT NOT NULL,
    tier TEXT NOT NULL CHECK (tier IN ('tier-1', 'tier-2', 'tier-3')),
    current_version TEXT NOT NULL,
    replicas INT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('healthy', 'degraded', 'down')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS deployments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    service_name TEXT NOT NULL REFERENCES services(name) ON DELETE CASCADE,
    version TEXT NOT NULL,
    previous_version TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    author TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'rolled_back', 'failed')),
    deployed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_deployments_service_time
    ON deployments (service_name, deployed_at DESC);

CREATE TABLE IF NOT EXISTS service_logs (
    id BIGSERIAL PRIMARY KEY,
    service_name TEXT NOT NULL REFERENCES services(name) ON DELETE CASCADE,
    level TEXT NOT NULL CHECK (level IN ('INFO', 'WARN', 'ERROR', 'FATAL')),
    error_code TEXT,
    message TEXT NOT NULL,
    logged_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_logs_service_time
    ON service_logs (service_name, logged_at DESC);

CREATE TABLE IF NOT EXISTS remediation_audit_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id TEXT NOT NULL,
    service_name TEXT NOT NULL REFERENCES services(name) ON DELETE CASCADE,
    action_type TEXT NOT NULL,
    parameters JSONB NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'edited', 'rejected')),
    approver_note TEXT,
    result JSONB NOT NULL,
    executed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_thread_id
    ON remediation_audit_log (thread_id);
