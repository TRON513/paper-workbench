CREATE TABLE hypothesis_jobs (
    run_id TEXT PRIMARY KEY REFERENCES research_runs(id) ON DELETE CASCADE,
    control TEXT NOT NULL DEFAULT 'active' CHECK (control IN ('active', 'paused')),
    scope_json TEXT NOT NULL,
    result_json TEXT
);

CREATE TABLE hypothesis_checkpoints (
    run_id TEXT NOT NULL REFERENCES hypothesis_jobs(run_id) ON DELETE CASCADE,
    phase TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (run_id, phase)
);
