CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    identity TEXT NOT NULL,
    title TEXT NOT NULL,
    bibtex_key TEXT,
    source_url TEXT,
    UNIQUE (project_id, identity),
    UNIQUE (project_id, id)
);

CREATE TABLE IF NOT EXISTS paper_versions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    page_count INTEGER NOT NULL CHECK (page_count > 0),
    searchable_pages INTEGER NOT NULL CHECK (searchable_pages BETWEEN 1 AND page_count),
    FOREIGN KEY (project_id, paper_id) REFERENCES papers(project_id, id),
    UNIQUE (project_id, sha256)
);

CREATE TABLE IF NOT EXISTS pdf_pages (
    id INTEGER PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES paper_versions(id),
    page_index INTEGER NOT NULL CHECK (page_index >= 1),
    text TEXT NOT NULL,
    UNIQUE (version_id, page_index)
);

CREATE VIRTUAL TABLE IF NOT EXISTS pdf_pages_fts
USING fts5(text, content='pdf_pages', content_rowid='id');

CREATE TRIGGER IF NOT EXISTS pdf_pages_index_insert AFTER INSERT ON pdf_pages BEGIN
    INSERT INTO pdf_pages_fts(rowid, text) VALUES (new.id, new.text);
END;
