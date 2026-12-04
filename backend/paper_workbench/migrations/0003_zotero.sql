CREATE TABLE zotero_sources (
    version_id TEXT NOT NULL REFERENCES paper_versions(id) ON DELETE CASCADE,
    server_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    attachment_key TEXT NOT NULL,
    item_version INTEGER NOT NULL,
    attachment_version INTEGER NOT NULL,
    PRIMARY KEY (version_id, server_id, item_key, attachment_key)
);
