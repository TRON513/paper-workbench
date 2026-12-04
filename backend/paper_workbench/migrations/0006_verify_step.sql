CREATE TABLE run_steps_next (
    run_id TEXT NOT NULL REFERENCES research_runs(id),
    step_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('collect', 'compare', 'verify')),
    version_id TEXT REFERENCES paper_versions(id),
    deps_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed')) DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    checkpoint_json TEXT,
    PRIMARY KEY (run_id, step_id)
);

INSERT INTO run_steps_next (rowid, run_id, step_id, kind, version_id, deps_json, status, attempts, checkpoint_json)
SELECT rowid, run_id, step_id, kind, version_id, deps_json, status, attempts, checkpoint_json FROM run_steps;

DROP TABLE run_steps;

ALTER TABLE run_steps_next RENAME TO run_steps;
