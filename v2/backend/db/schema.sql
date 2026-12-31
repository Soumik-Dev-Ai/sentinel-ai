-- Sentinel AI 2.0 — Turso (libSQL) & Local SQLite Schema (Phase 06)

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    timestamp INTEGER NOT NULL,
    goal TEXT NOT NULL,
    success INTEGER NOT NULL,
    steps INTEGER NOT NULL DEFAULT 0,
    corrections INTEGER NOT NULL DEFAULT 0,
    elapsed REAL NOT NULL DEFAULT 0,
    provider TEXT NOT NULL DEFAULT '',
    tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    metadata TEXT NOT NULL DEFAULT '{}',
    owner_id TEXT NOT NULL DEFAULT 'local'
);

CREATE INDEX IF NOT EXISTS idx_runs_timestamp ON runs(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_runs_owner_ts ON runs(owner_id, timestamp DESC);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT 'local',
    project_id TEXT NOT NULL DEFAULT 'default',
    eval_arm TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    goal TEXT NOT NULL,
    summary TEXT NOT NULL,
    error_signature TEXT,
    strategy TEXT,
    success INTEGER NOT NULL DEFAULT 1,
    provenance TEXT NOT NULL DEFAULT 'live',
    verification_status TEXT NOT NULL DEFAULT 'unverified',
    embedder TEXT NOT NULL DEFAULT 'local_hash',
    dim INTEGER NOT NULL DEFAULT 256,
    embed_version TEXT NOT NULL DEFAULT 'v1',
    schema_version INTEGER NOT NULL DEFAULT 2,
    created_ts REAL NOT NULL,
    expires_at REAL,
    deleted INTEGER NOT NULL DEFAULT 0,
    metadata TEXT NOT NULL DEFAULT '{}',
    embedding F32_BLOB(256)
);

CREATE INDEX IF NOT EXISTS idx_memories_kind ON memories(kind);
CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(owner_id, project_id, eval_arm, kind, deleted, created_ts);
CREATE INDEX IF NOT EXISTS idx_memories_content ON memories(content_hash, owner_id, project_id, eval_arm, kind);

CREATE TABLE IF NOT EXISTS memory_outbox (
    op_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    op TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_ts REAL NOT NULL,
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_outbox_status_ts ON memory_outbox(status, updated_ts);

CREATE TABLE IF NOT EXISTS eval_jobs (
    job_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT 'local',
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    current_goal TEXT NOT NULL DEFAULT '',
    sc_enabled INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0,
    created_ts INTEGER NOT NULL,
    updated_ts INTEGER NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_eval_jobs_owner_ts ON eval_jobs(owner_id, created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_eval_jobs_status ON eval_jobs(status);
