CREATE INDEX paper_versions_by_hash ON paper_versions(sha256);

CREATE TRIGGER pdf_pages_index_delete AFTER DELETE ON pdf_pages BEGIN
    INSERT INTO pdf_pages_fts(pdf_pages_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;

CREATE TRIGGER paper_card_index_delete AFTER DELETE ON paper_card_revisions BEGIN
    DELETE FROM paper_card_fts WHERE rowid = old.rowid;
END;
