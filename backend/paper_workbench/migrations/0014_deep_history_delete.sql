CREATE TABLE paper_card_revisions_next (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    version_id TEXT NOT NULL REFERENCES paper_versions(id),
    run_id TEXT REFERENCES research_runs(id) ON DELETE SET NULL,
    contract INTEGER NOT NULL,
    model_signature TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('generated', 'evidence_only')),
    card_json TEXT NOT NULL,
    source_text_revision INTEGER NOT NULL DEFAULT 0 CHECK (source_text_revision >= 0)
);

-- The separate FTS table uses these rowids as its keys.
INSERT INTO paper_card_revisions_next
    (rowid, id, project_id, version_id, run_id, contract, model_signature, status, card_json, source_text_revision)
SELECT rowid, id, project_id, version_id, run_id, contract, model_signature, status, card_json, source_text_revision
FROM paper_card_revisions;

CREATE TABLE deep_research_items_next (
    run_id TEXT NOT NULL REFERENCES deep_research_jobs(run_id),
    ordinal INTEGER NOT NULL,
    version_id TEXT NOT NULL REFERENCES paper_versions(id),
    sha256 TEXT NOT NULL,
    page_count INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed', 'reused', 'failed')),
    card_id TEXT REFERENCES paper_card_revisions_next(id),
    error TEXT,
    PRIMARY KEY (run_id, version_id),
    UNIQUE (run_id, ordinal)
);

INSERT INTO deep_research_items_next (run_id, ordinal, version_id, sha256, page_count, status, card_id, error)
SELECT run_id, ordinal, version_id, sha256, page_count, status, card_id, error
FROM deep_research_items;

DROP TABLE deep_research_items;
DROP TABLE paper_card_revisions;
ALTER TABLE paper_card_revisions_next RENAME TO paper_card_revisions;
ALTER TABLE deep_research_items_next RENAME TO deep_research_items;

CREATE INDEX paper_cards_by_version ON paper_card_revisions(project_id, version_id, contract, model_signature);
CREATE INDEX paper_cards_by_run ON paper_card_revisions(run_id);
CREATE INDEX deep_items_by_state ON deep_research_items(run_id, status, ordinal);
