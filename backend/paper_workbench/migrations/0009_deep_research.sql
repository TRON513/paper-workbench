ALTER TABLE research_runs ADD COLUMN job_kind TEXT NOT NULL DEFAULT 'standard'
    CHECK (job_kind IN ('standard', 'deep_research'));

CREATE TABLE deep_research_jobs (
    run_id TEXT PRIMARY KEY REFERENCES research_runs(id),
    control TEXT NOT NULL DEFAULT 'active' CHECK (control IN ('active', 'paused')),
    result_json TEXT
);

CREATE TABLE paper_card_revisions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    version_id TEXT NOT NULL REFERENCES paper_versions(id),
    run_id TEXT NOT NULL REFERENCES research_runs(id),
    contract INTEGER NOT NULL,
    model_signature TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('generated', 'evidence_only')),
    card_json TEXT NOT NULL
);

CREATE INDEX paper_cards_by_version
ON paper_card_revisions(project_id, version_id, contract, model_signature);

CREATE VIRTUAL TABLE paper_card_fts USING fts5(search_text);

CREATE TABLE deep_research_items (
    run_id TEXT NOT NULL REFERENCES deep_research_jobs(run_id),
    ordinal INTEGER NOT NULL,
    version_id TEXT NOT NULL REFERENCES paper_versions(id),
    sha256 TEXT NOT NULL,
    page_count INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed', 'reused', 'failed')),
    card_id TEXT REFERENCES paper_card_revisions(id),
    error TEXT,
    PRIMARY KEY (run_id, version_id),
    UNIQUE (run_id, ordinal)
);

CREATE INDEX deep_items_by_state ON deep_research_items(run_id, status, ordinal);
