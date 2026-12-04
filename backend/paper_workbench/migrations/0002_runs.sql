CREATE TABLE research_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    request_json TEXT NOT NULL,
    idempotency_key TEXT,
    model_label TEXT NOT NULL,
    model_signature TEXT,
    memory_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'awaiting_review', 'completed', 'failed', 'cancelled')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    generation INTEGER NOT NULL DEFAULT 1,
    lease_owner TEXT,
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    lease_until REAL,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    model_calls INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    followup_note TEXT,
    error TEXT,
    UNIQUE (project_id, idempotency_key)
);

CREATE INDEX research_runs_by_status ON research_runs(status, created_at);
CREATE INDEX research_runs_by_project ON research_runs(project_id, created_at DESC);

CREATE TABLE run_steps (
    run_id TEXT NOT NULL REFERENCES research_runs(id),
    step_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('collect', 'compare')),
    version_id TEXT REFERENCES paper_versions(id),
    deps_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed')) DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    checkpoint_json TEXT,
    PRIMARY KEY (run_id, step_id)
);

CREATE TABLE run_events (
    run_id TEXT NOT NULL REFERENCES research_runs(id),
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    created_at REAL NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE research_reports (
    run_id TEXT NOT NULL REFERENCES research_runs(id),
    revision INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'confirmed')),
    report_json TEXT NOT NULL,
    PRIMARY KEY (run_id, revision)
);

CREATE TABLE project_memories (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    text TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('candidate', 'confirmed', 'revoked')),
    updated_at REAL NOT NULL
);

CREATE INDEX memories_by_project ON project_memories(project_id, state, updated_at DESC);
