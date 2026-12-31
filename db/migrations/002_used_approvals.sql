-- One row per consumed HITL approval. The primary key is what makes an approval single-use.
CREATE TABLE IF NOT EXISTS used_approvals (
    approval_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    used_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
