ALTER TABLE paper_versions ADD COLUMN text_revision INTEGER NOT NULL DEFAULT 0
    CHECK (text_revision >= 0);

ALTER TABLE paper_card_revisions ADD COLUMN source_text_revision INTEGER NOT NULL DEFAULT 0
    CHECK (source_text_revision >= 0);

CREATE TRIGGER pdf_pages_index_update AFTER UPDATE OF text ON pdf_pages
WHEN old.text <> new.text BEGIN
    INSERT INTO pdf_pages_fts(pdf_pages_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO pdf_pages_fts(rowid, text) VALUES (new.id, new.text);
END;
