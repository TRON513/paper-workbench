from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .bibliography import arxiv_reference, normalized_arxiv
from .db import WorkbenchDatabase
from .ingest import PaperMetadata, extract_pages, read_metadata

logger = logging.getLogger(__name__)

_VERSION_COLUMNS = """
    v.*, p.title, p.bibtex_key, p.source_url, p.tags_json, p.reading_status,
    p.authors_json, p.publication_year AS year, p.venue, p.doi, p.arxiv_id, p.abstract,
    v.text_revision,
    (
        SELECT json_group_array(json_object(
            'server_id', z.server_id, 'item_key', z.item_key, 'attachment_key', z.attachment_key,
            'item_version', z.item_version, 'attachment_version', z.attachment_version
        ))
        FROM zotero_sources z WHERE z.version_id = v.id
    ) AS zotero_sources
"""

_BIBLIOGRAPHY_COLUMNS = {
    "title": "title", "authors": "authors_json", "year": "publication_year", "venue": "venue",
    "doi": "doi", "arxiv_id": "arxiv_id", "abstract": "abstract", "source_url": "source_url",
    "bibtex_key": "bibtex_key",
}
_PATCH_COLUMNS = {"tags": "tags_json", "reading_status": "reading_status", **_BIBLIOGRAPHY_COLUMNS}
_IDENTIFIER_FIELDS = ("doi", "arxiv_id")


class PaperConflict(ValueError):
    def __init__(self, message: str, code: str = "paper_identity_conflict"):
        super().__init__(message)
        self.code = code


class ProjectHasActiveRuns(Exception):
    pass


_SEARCH_STOPWORDS = frozenset("""
    a about after again all am an and any are as at be because been before being both but by
    can could did do does doing down during each for from further had has have having here how
    i if in into is it its just me might more most my no nor of off on once only or other our
    out over please same should so some such than that the their them then there these they
    this those through to too under until up upon us use used very was we were what when where
    which while who whom why will with would you your tell
""".split())


def project_query_terms(query: str) -> list[str]:
    # Separate Han text from adjoining scientific terms such as "FastV的实验".
    terms = dict.fromkeys(re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", query.casefold()))
    return [term for term in terms if term not in _SEARCH_STOPWORDS][:20]


class LibraryStore:
    def __init__(self, data_dir: Path):
        self.assets = data_dir / "pdfs"
        self.assets.mkdir(parents=True, exist_ok=True)
        self.db = WorkbenchDatabase(data_dir / "workbench.sqlite")

    def projects(self) -> list[dict]:
        with self.db.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT id, name FROM projects ORDER BY rowid DESC")]

    def create_project(self, name: str) -> dict:
        project = {"id": str(uuid4()), "name": name}
        with self.db.connect() as connection:
            connection.execute("INSERT INTO projects (id, name) VALUES (:id, :name)", project)
        return project

    def project(self, project_id: str) -> dict:
        with self.db.connect() as connection:
            project = connection.execute(
                """SELECT p.id, p.name,
                          (SELECT count(*) FROM papers WHERE project_id = p.id) AS paper_count,
                          (SELECT count(*) FROM research_runs WHERE project_id = p.id) AS run_count,
                          (SELECT count(*) FROM research_runs WHERE project_id = p.id
                            AND status IN ('queued', 'running')) AS active_run_count
                   FROM projects p WHERE p.id = ?""", (project_id,),
            ).fetchone()
            if project is None:
                raise LookupError("Project not found.")
            return dict(project)

    def rename_project(self, project_id: str, name: str) -> dict:
        with self.db.connect() as connection:
            updated = connection.execute("UPDATE projects SET name = ? WHERE id = ?", (name, project_id))
            if updated.rowcount != 1:
                raise LookupError("Project not found.")
        return {"id": project_id, "name": name}

    def delete_project(self, project_id: str) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_project(connection, project_id)
            active = connection.execute(
                "SELECT 1 FROM research_runs WHERE project_id = ? AND status IN ('queued', 'running') LIMIT 1",
                (project_id,),
            ).fetchone()
            if active:
                raise ProjectHasActiveRuns("请先完成或取消尚未结束的后台任务。")
            digests = [row["sha256"] for row in connection.execute(
                "SELECT sha256 FROM paper_versions WHERE project_id = ?", (project_id,),
            )]
            for table in ("deep_research_items", "deep_research_jobs", "run_steps", "run_events", "research_reports"):
                connection.execute(
                    f"DELETE FROM {table} WHERE run_id IN (SELECT id FROM research_runs WHERE project_id = ?)",
                    (project_id,),
                )
            connection.execute(
                "DELETE FROM pdf_pages WHERE version_id IN (SELECT id FROM paper_versions WHERE project_id = ?)",
                (project_id,),
            )
            for table in ("paper_card_revisions", "research_runs", "project_memories", "method_tree_seed_nodes",
                          "method_tree_nodes", "paper_versions", "papers"):
                connection.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
            connection.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        if digests:
            self._remove_unused_pdfs(digests)

    def _remove_unused_pdfs(self, digests: list[str]) -> None:
        # Recheck after committing the deletion while holding the same write lock as PDF imports.
        try:
            with self.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                unused = connection.execute(
                    """SELECT value FROM json_each(?)
                       WHERE NOT EXISTS (SELECT 1 FROM paper_versions WHERE sha256 = value)""",
                    (json.dumps(digests),),
                ).fetchall()
                for (digest,) in unused:
                    try:
                        (self.assets / f"{digest}.pdf").unlink(missing_ok=True)
                    except OSError as error:
                        logger.warning("Could not remove unused PDF (%s)", type(error).__name__)
        except sqlite3.OperationalError as error:
            logger.warning("Could not check for unused PDFs (%s)", type(error).__name__)

    def check_project(self, project_id: str) -> None:
        with self.db.connect() as connection:
            self._require_project(connection, project_id)

    @staticmethod
    def _require_project(connection: sqlite3.Connection, project_id: str) -> None:
        if connection.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
            raise LookupError("Project not found.")

    def import_pdf(
        self,
        project_id: str,
        filename: str,
        pdf_bytes: bytes,
        bibtex: bytes | None,
        bibtex_key: str | None,
        *,
        preview_token: str | None = None,
    ) -> tuple[dict, bool]:
        self.check_project(project_id)
        digest = hashlib.sha256(pdf_bytes).hexdigest()
        metadata = read_metadata(filename, digest, bibtex, bibtex_key)
        return self._import_version(project_id, pdf_bytes, digest, metadata, preview_token=preview_token)

    def preview_pdf(
        self, project_id: str, filename: str, pdf_bytes: bytes, bibtex: bytes | None, bibtex_key: str | None,
    ) -> dict:
        self.check_project(project_id)
        if not pdf_bytes.startswith(b"%PDF-"):
            raise ValueError("Upload a PDF file.")
        digest = hashlib.sha256(pdf_bytes).hexdigest()
        metadata = read_metadata(filename, digest, bibtex, bibtex_key)
        with self.db.connect() as connection:
            decision = self._import_decision(connection, project_id, digest, metadata)
        if decision["status"] != "conflict":
            decision["preview_token"] = self._preview_token(project_id, digest, metadata, decision)
        return decision

    def import_zotero_pdf(
        self, project_id: str, pdf_bytes: bytes, metadata: PaperMetadata, source: dict,
    ) -> tuple[dict, bool]:
        return self._import_version(project_id, pdf_bytes, hashlib.sha256(pdf_bytes).hexdigest(), metadata, source)

    def _import_version(
        self, project_id: str, pdf_bytes: bytes, digest: str, metadata: PaperMetadata, source: dict | None = None,
        *, preview_token: str | None = None,
    ) -> tuple[dict, bool]:
        with self.db.connect() as connection:
            decision = self._import_decision(connection, project_id, digest, metadata, source)
        self._check_import_decision(project_id, digest, metadata, decision, preview_token)
        pages = [] if decision["status"] == "same_pdf" else extract_pages(pdf_bytes)
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_project(connection, project_id)
            decision = self._import_decision(connection, project_id, digest, metadata, source)
            self._check_import_decision(project_id, digest, metadata, decision, preview_token)
            matches = decision["matches"]
            if decision["status"] == "same_pdf":
                existing = self._find_version(connection, project_id, sha256=digest)
                self._fill_bibliography(connection, existing["paper_id"], metadata)
                if source is not None:
                    self._add_zotero_source(connection, existing["id"], source)
                return self._find_version(connection, project_id, sha256=digest), False

            if matches:
                paper_id = matches[0]["paper_id"]
            else:
                paper_id = str(uuid4())
                identity = f"paper:{paper_id}" if metadata.doi or metadata.arxiv_id else metadata.identity
                connection.execute(
                    "INSERT INTO papers (id, project_id, identity, title) VALUES (?, ?, ?, ?)",
                    (paper_id, project_id, identity, metadata.title),
                )
            self._fill_bibliography(connection, paper_id, metadata)
            self._save_asset(digest, pdf_bytes)
            version_id = str(uuid4())
            connection.execute(
                """
                INSERT INTO paper_versions (id, project_id, paper_id, sha256, page_count, searchable_pages)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (version_id, project_id, paper_id, digest, len(pages), sum(bool(text.strip()) for text in pages)),
            )
            connection.executemany(
                "INSERT INTO pdf_pages (version_id, page_index, text) VALUES (?, ?, ?)",
                ((version_id, page_index, text) for page_index, text in enumerate(pages, 1)),
            )
            if source is not None:
                self._add_zotero_source(connection, version_id, source)
        return self.version(project_id, version_id, include_organization=True), True

    @staticmethod
    def _import_decision(connection, project_id, digest, metadata, source=None) -> dict:
        parameters = {
            "project_id": project_id,
            "digest": digest,
            "doi": metadata.doi,
            "arxiv": metadata.arxiv_id,
            "identity": metadata.identity,
            "server_id": source["server_id"] if source else None,
            "item_key": source["item_key"] if source else None,
        }
        rows = connection.execute(
            """
            WITH matches AS (
                SELECT p.id AS paper_id, p.title, p.doi AS current_doi, p.arxiv_id AS current_arxiv, p.arxiv_from_doi,
                    p.doi = :doi AS doi, (p.arxiv_id = :arxiv OR p.arxiv_from_doi = :arxiv) AS arxiv,
                    p.identity = :identity AS identity,
                    EXISTS(SELECT 1 FROM paper_versions v
                           WHERE v.project_id = p.project_id AND v.paper_id = p.id AND v.sha256 = :digest) AS sha256,
                    EXISTS(SELECT 1 FROM paper_versions v JOIN zotero_sources z ON z.version_id = v.id
                           WHERE v.project_id = p.project_id AND v.paper_id = p.id AND z.server_id = :server_id
                             AND z.item_key = :item_key) AS zotero
                FROM papers p WHERE p.project_id = :project_id
            )
            SELECT * FROM matches WHERE sha256 OR doi OR arxiv OR zotero OR identity ORDER BY paper_id
            """,
            parameters,
        ).fetchall()
        matches = []
        conflicting_metadata = False
        same_pdf = False
        for row in rows:
            reasons = [reason for reason in ("sha256", "doi", "arxiv", "zotero", "identity") if row[reason]]
            # A BibTeX key and title are a legacy fallback. Distinct asserted IDs take precedence.
            if reasons == ["identity"] and metadata.identity.startswith("bibtex:") and (metadata.doi or metadata.arxiv_id):
                continue
            matches.append({"paper_id": row["paper_id"], "title": row["title"], "reasons": reasons})
            same_pdf = same_pdf or bool(row["sha256"])
            conflicting_metadata = conflicting_metadata or bool(
                (metadata.doi and row["current_doi"] and metadata.doi != row["current_doi"])
                or (metadata.arxiv_id and any(
                    value and value != metadata.arxiv_id for value in (row["current_arxiv"], row["arxiv_from_doi"])
                ))
            )
        if len(matches) > 1 or conflicting_metadata:
            status = "conflict"
        elif same_pdf:
            status = "same_pdf"
        elif matches:
            status = "new_version"
        else:
            status = "new_paper"
        return {"status": status, "title": metadata.title, "matches": matches}

    @staticmethod
    def _preview_token(project_id, digest, metadata, decision):
        payload = {"project": project_id, "sha256": digest, "metadata": asdict(metadata), "decision": decision}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def _check_import_decision(cls, project_id, digest, metadata, decision, preview_token):
        if preview_token is not None and cls._preview_token(project_id, digest, metadata, decision) != preview_token:
            raise PaperConflict("The import decision changed. Preview the PDF again.", "paper_preview_stale")
        if decision["status"] == "conflict":
            raise PaperConflict("The PDF identifiers or import source conflict with existing paper records.")

    @staticmethod
    def _fill_bibliography(connection, paper_id: str, metadata: PaperMetadata) -> None:
        row = connection.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
        edited = set(json.loads(row["edited_bibliography_json"]))
        if any(getattr(metadata, field) and row[field] and getattr(metadata, field) != row[field]
               for field in _IDENTIFIER_FIELDS):
            return
        values = {}
        for field, column in _BIBLIOGRAPHY_COLUMNS.items():
            value = getattr(metadata, field)
            current = json.loads(row[column]) if field == "authors" else row[column]
            if field not in edited and not current and value:
                values[column] = json.dumps(value, ensure_ascii=False) if field == "authors" else value
        if values:
            if "doi" in values:
                values["arxiv_from_doi"] = normalized_arxiv(values["doi"])
            assignments = ", ".join(f"{column} = ?" for column in values)
            connection.execute(f"UPDATE papers SET {assignments} WHERE id = ?", (*values.values(), paper_id))

    def versions(self, project_id: str) -> list[dict]:
        self.check_project(project_id)
        with self.db.connect() as connection:
            return [
                self._decode_version(row) for row in connection.execute(
                    f"""
                    SELECT {_VERSION_COLUMNS}
                    FROM paper_versions v JOIN papers p ON p.id = v.paper_id
                    WHERE v.project_id = ? ORDER BY v.rowid DESC
                    """,
                    (project_id,),
                )
            ]

    def version(self, project_id: str, version_id: str, *, include_organization: bool = False) -> dict:
        with self.db.connect() as connection:
            row = self._find_version(connection, project_id, version_id=version_id)
        if row is None:
            raise LookupError("Paper version not found.")
        if not include_organization:
            # Research evidence and report exports use the version, independently of library organization.
            for field in ("tags", "reading_status", "authors", "year", "venue", "doi", "arxiv_id", "abstract"):
                del row[field]
        return row

    def update_paper_metadata(self, project_id: str, paper_id: str, **patch) -> dict:
        values = {
            _PATCH_COLUMNS[field]: json.dumps(value, ensure_ascii=False) if field in {"tags", "authors"} else value
            for field, value in patch.items()
        }
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT * FROM papers WHERE project_id = ? AND id = ?", (project_id, paper_id),
            ).fetchone()
            if current is None:
                raise LookupError("Paper not found.")
            if patch.keys() & set(_IDENTIFIER_FIELDS):
                next_doi = patch.get("doi", current["doi"])
                next_arxiv = patch.get("arxiv_id", current["arxiv_id"])
                try:
                    effective_arxiv = arxiv_reference(next_doi, next_arxiv)
                except ValueError as error:
                    raise PaperConflict(str(error)) from error
                arxiv_changed = (
                    effective_arxiv and effective_arxiv not in {current["arxiv_id"], current["arxiv_from_doi"]}
                )
                doi_changed = next_doi and next_doi != current["doi"]
                duplicate = connection.execute("""
                    SELECT id FROM papers WHERE project_id = ? AND id <> ?
                        AND (doi = ? OR arxiv_id = ? OR arxiv_from_doi = ?)
                    LIMIT 1
                    """, (project_id, paper_id, next_doi if doi_changed else None,
                          effective_arxiv if arxiv_changed else None, effective_arxiv if arxiv_changed else None),
                ).fetchone()
                if duplicate:
                    raise PaperConflict("Another paper in this project already has that identifier.")
                if "doi" in values:
                    values["arxiv_from_doi"] = normalized_arxiv(next_doi)
            edited = set(json.loads(current["edited_bibliography_json"]))
            edited.update(patch.keys() & _BIBLIOGRAPHY_COLUMNS.keys())
            values["edited_bibliography_json"] = json.dumps(sorted(edited))
            assignments = ", ".join(f"{column} = ?" for column in values)
            row = connection.execute(
                f"UPDATE papers SET {assignments} WHERE id = ? RETURNING *", (*values.values(), paper_id),
            ).fetchone()
            result = {field: row[column] for field, column in _PATCH_COLUMNS.items()}
            result["paper_id"] = paper_id
            result["tags"] = json.loads(result["tags"])
            result["authors"] = json.loads(result["authors"])
            return result

    def pdf(self, project_id: str, version_id: str) -> Path:
        version = self.version(project_id, version_id)
        path = self.assets / f"{version['sha256']}.pdf"
        if not path.is_file():
            raise LookupError("PDF asset not found.")
        return path

    def search_passages(self, project_id: str, version_id: str, query: str, limit: int = 5) -> list[dict]:
        self.version(project_id, version_id)
        terms = list(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold())))[:12]
        if not terms:
            raise ValueError("The search query needs at least one word.")
        if not 1 <= limit <= 20:
            raise ValueError("Search limit must be between 1 and 20.")
        expression = " OR ".join(f'"{term}"' for term in terms)
        with self.db.connect() as connection:
            return [
                dict(row) for row in connection.execute(
                    """
                    SELECT p.version_id, p.page_index,
                           snippet(pdf_pages_fts, 0, '', '', ' … ', 32) AS snippet
                    FROM pdf_pages_fts JOIN pdf_pages p ON p.id = pdf_pages_fts.rowid
                    WHERE pdf_pages_fts MATCH ? AND p.version_id = ?
                    ORDER BY bm25(pdf_pages_fts), p.page_index LIMIT ?
                    """,
                    (expression, version_id, limit),
                )
            ]

    def search_scope(self, project_id: str, version_ids: list[str] | None) -> dict[str, str]:
        """Resolve a snapshot of eligible version IDs and their titles."""
        self.check_project(project_id)
        with self.db.connect() as connection:
            if version_ids is None:
                rows = connection.execute(
                    """
                    SELECT v.id, p.title FROM paper_versions v JOIN papers p ON p.id = v.paper_id
                    WHERE v.rowid IN (
                        SELECT max(rowid) FROM paper_versions WHERE project_id = ? GROUP BY paper_id
                    ) ORDER BY v.rowid DESC
                    """,
                    (project_id,),
                )
                return dict(rows)
            rows = dict(connection.execute(
                """
                SELECT v.id, p.title FROM paper_versions v JOIN papers p ON p.id = v.paper_id
                WHERE v.project_id = ? AND v.id IN (SELECT value FROM json_each(?))
                """,
                (project_id, json.dumps(version_ids)),
            ))
        if len(rows) != len(set(version_ids)):
            raise LookupError("Paper version not found in this project.")
        return {version_id: rows[version_id] for version_id in version_ids}

    def search_project_passages(
        self, project_id: str, version_ids: list[str], query: str, limit: int,
    ) -> list[dict]:
        terms = project_query_terms(query)
        if not terms or not version_ids:
            return []
        expression = " OR ".join(f'"{term}"' for term in terms)
        with self.db.connect() as connection:
            return [dict(row) for row in connection.execute(
                """
                SELECT p.version_id, p.page_index,
                       snippet(pdf_pages_fts, 0, '', '', '', 55) AS quote
                FROM pdf_pages_fts JOIN pdf_pages p ON p.id = pdf_pages_fts.rowid
                JOIN paper_versions v ON v.id = p.version_id
                WHERE pdf_pages_fts MATCH ? AND v.project_id = ?
                  AND p.version_id IN (SELECT value FROM json_each(?))
                ORDER BY bm25(pdf_pages_fts), p.version_id, p.page_index LIMIT ?
                """,
                (expression, project_id, json.dumps(version_ids), limit),
            )]

    def read_pdf_page(self, project_id: str, version_id: str, page_index: int) -> dict:
        self.version(project_id, version_id)
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT version_id, page_index, text FROM pdf_pages WHERE version_id = ? AND page_index = ?",
                (version_id, page_index),
            ).fetchone()
        if row is None:
            raise LookupError("PDF page not found.")
        return dict(row)

    def full_text(self, project_id: str, version_id: str) -> list[tuple[int, str]]:
        self.version(project_id, version_id)
        with self.db.connect() as connection:
            return [
                (row["page_index"], row["text"])
                for row in connection.execute(
                    "SELECT page_index, text FROM pdf_pages WHERE version_id = ? ORDER BY page_index", (version_id,),
                )
            ]

    @staticmethod
    def _find_version(connection, project_id: str, *, version_id: str | None = None, sha256: str | None = None) -> dict | None:
        row = connection.execute(
            f"""
            SELECT {_VERSION_COLUMNS}
            FROM paper_versions v JOIN papers p ON p.id = v.paper_id
            WHERE v.project_id = ? AND (v.id = ? OR v.sha256 = ?)
            """,
            (project_id, version_id, sha256),
        ).fetchone()
        return LibraryStore._decode_version(row) if row is not None else None

    @staticmethod
    def _decode_version(row) -> dict:
        version = dict(row)
        version["tags"] = json.loads(version.pop("tags_json"))
        version["authors"] = json.loads(version.pop("authors_json"))
        version["zotero_sources"] = json.loads(version["zotero_sources"])
        return version

    @staticmethod
    def _add_zotero_source(connection, version_id: str, source: dict) -> None:
        connection.execute(
            """
            INSERT INTO zotero_sources (version_id, server_id, item_key, attachment_key, item_version, attachment_version)
            VALUES (:version_id, :server_id, :item_key, :attachment_key, :item_version, :attachment_version)
            ON CONFLICT (version_id, server_id, item_key, attachment_key) DO UPDATE SET
                item_version = excluded.item_version, attachment_version = excluded.attachment_version
            WHERE excluded.item_version >= zotero_sources.item_version
              AND excluded.attachment_version >= zotero_sources.attachment_version
            """,
            {"version_id": version_id, **source},
        )

    def _save_asset(self, digest: str, pdf_bytes: bytes) -> None:
        destination = self.assets / f"{digest}.pdf"
        if destination.exists():
            return
        with NamedTemporaryFile(dir=self.assets, suffix=".tmp", delete=False) as temporary:
            path = Path(temporary.name)
        try:
            path.write_bytes(pdf_bytes)
            path.replace(destination)
        finally:
            path.unlink(missing_ok=True)
