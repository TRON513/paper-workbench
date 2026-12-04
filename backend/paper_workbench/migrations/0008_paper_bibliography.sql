ALTER TABLE papers ADD COLUMN authors_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(authors_json) AND json_type(authors_json) = 'array');
ALTER TABLE papers ADD COLUMN publication_year INTEGER CHECK (publication_year BETWEEN 1000 AND 9999);
ALTER TABLE papers ADD COLUMN venue TEXT;
ALTER TABLE papers ADD COLUMN doi TEXT;
ALTER TABLE papers ADD COLUMN arxiv_id TEXT;
ALTER TABLE papers ADD COLUMN arxiv_from_doi TEXT;
ALTER TABLE papers ADD COLUMN abstract TEXT;
ALTER TABLE papers ADD COLUMN edited_bibliography_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(edited_bibliography_json) AND json_type(edited_bibliography_json) = 'array');

CREATE INDEX papers_by_doi ON papers (project_id, doi) WHERE doi IS NOT NULL;
CREATE INDEX papers_by_arxiv ON papers (project_id, arxiv_id) WHERE arxiv_id IS NOT NULL;
CREATE INDEX papers_by_arxiv_doi ON papers (project_id, arxiv_from_doi) WHERE arxiv_from_doi IS NOT NULL;
