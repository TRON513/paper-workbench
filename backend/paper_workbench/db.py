from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Iterator

from .bibliography import normalized_arxiv, normalized_doi

MIGRATIONS = (
    "0001_library.sql",
    "0002_runs.sql",
    "0003_zotero.sql",
    "0004_worker_heartbeat.sql",
    "0005_followup_scope.sql",
    "0006_verify_step.sql",
    "0007_paper_metadata.sql",
    "0008_paper_bibliography.sql",
    "0009_deep_research.sql",
    "0010_deep_research_records.sql",
    "0011_deep_report_sections.sql",
    "0012_method_tree.sql",
    "0013_pdf_text_revision.sql",
    "0014_deep_history_delete.sql",
    "0015_project_delete.sql",
    "0016_hypothesis_research.sql",
)


class WorkbenchDatabase:
    def __init__(self, path: Path):
        self.path = path
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
            if schema_version > len(MIGRATIONS):
                raise RuntimeError(f"Unsupported workbench schema version {schema_version}")
            for version, filename in enumerate(MIGRATIONS[schema_version:], schema_version + 1):
                migration = files(__package__).joinpath("migrations", filename)
                statement = ""
                for line in migration.read_text(encoding="utf-8").splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        connection.execute(statement)
                        statement = ""
                if statement.strip():
                    raise RuntimeError(f"Incomplete SQL in {filename}")
                if filename == "0008_paper_bibliography.sql":
                    self._backfill_identifiers(connection)
                connection.execute(f"PRAGMA user_version = {version}")

    @staticmethod
    def _backfill_identifiers(connection: sqlite3.Connection) -> None:
        rows = connection.execute("SELECT id, identity, source_url FROM papers").fetchall()
        for row in rows:
            paper_id, identity, source_url = row
            doi = normalized_doi(identity) if identity.startswith("doi:") else None
            arxiv = normalized_arxiv(identity) if identity.startswith("arxiv:") else None
            if source_url and source_url.lower().startswith(("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/")):
                doi = doi or normalized_doi(source_url)
            arxiv = arxiv or normalized_arxiv(source_url) or normalized_arxiv(doi)
            if identity.startswith(("doi:", "arxiv:")):
                identity = f"paper:{paper_id}"
            connection.execute(
                "UPDATE papers SET identity = ?, doi = ?, arxiv_id = ?, arxiv_from_doi = ? WHERE id = ?",
                (identity, doi, arxiv, normalized_arxiv(doi), paper_id),
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()
