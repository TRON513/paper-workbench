from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from .config import get_settings
from .db import WorkbenchDatabase
from .ingest import extract_pages


@dataclass(frozen=True)
class _Snapshot:
    version_id: str
    sha256: str
    text_revision: int
    pages: tuple[str, ...]


def _snapshot(connection: sqlite3.Connection, project_id: str, version_id: str) -> _Snapshot:
    version = connection.execute(
        "SELECT * FROM paper_versions WHERE id = ? AND project_id = ?", (version_id, project_id),
    ).fetchone()
    if version is None:
        raise LookupError(f"PDF version {version_id} was not found in project {project_id}.")
    pages = connection.execute(
        "SELECT page_index, text FROM pdf_pages WHERE version_id = ? ORDER BY page_index", (version_id,),
    ).fetchall()
    if [page["page_index"] for page in pages] != list(range(1, version["page_count"] + 1)):
        raise ValueError(f"Stored page sequence is incomplete for version {version_id}.")
    return _Snapshot(
        version_id, version["sha256"], version["text_revision"] if "text_revision" in version.keys() else 0,
        tuple(row["text"] for row in pages),
    )


def repair_pdf_text(
    data_dir: Path, project_id: str, version_ids: list[str], *, apply: bool = False,
) -> list[dict]:
    """Re-extract indexed text for an explicit set of archived versions."""
    if not version_ids or len(set(version_ids)) != len(version_ids):
        raise ValueError("Specify one or more distinct PDF versions.")
    db_path = data_dir / "workbench.sqlite"
    if not db_path.is_file():
        raise LookupError("No workbench database in the selected data directory.")
    # Query-only mode also supports WAL databases whose shared-memory file is absent.
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=rw", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        snapshots = [_snapshot(connection, project_id, version_id) for version_id in version_ids]

    repairs = []
    results = []
    for snapshot in snapshots:
        pdf_bytes = (data_dir / "pdfs" / f"{snapshot.sha256}.pdf").read_bytes()
        if hashlib.sha256(pdf_bytes).hexdigest() != snapshot.sha256:
            raise ValueError(f"Archived PDF digest changed for version {snapshot.version_id}.")
        pages = extract_pages(pdf_bytes)
        if len(pages) != len(snapshot.pages):
            raise ValueError(f"Extracted page count changed for version {snapshot.version_id}.")
        searchable = sum(bool(text.strip()) for text in pages)
        if not searchable:
            raise ValueError(f"Archived PDF has no searchable pages for version {snapshot.version_id}.")
        changed = [(index, after) for index, (before, after) in enumerate(zip(snapshot.pages, pages, strict=True), 1)
                   if before != after]
        if changed:
            repairs.append((snapshot, changed, searchable))
        results.append({
            "version_id": snapshot.version_id,
            "page_count": len(pages),
            "changed_pages": [index for index, _ in changed],
            "searchable_pages": searchable,
            "text_revision": snapshot.text_revision,
            "proposed_text_revision": snapshot.text_revision + int(bool(changed)),
        })

    if apply and repairs:
        with WorkbenchDatabase(db_path).connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for snapshot, changed, searchable in repairs:
                if _snapshot(connection, project_id, snapshot.version_id) != snapshot:
                    raise ValueError(f"Source text changed during repair for version {snapshot.version_id}. Rerun the command.")
                connection.executemany(
                    "UPDATE pdf_pages SET text = ? WHERE version_id = ? AND page_index = ?",
                    ((text, snapshot.version_id, page) for page, text in changed),
                )
                connection.execute(
                    """UPDATE paper_versions SET text_revision = text_revision + 1, searchable_pages = ?
                       WHERE id = ? AND project_id = ?""",
                    (searchable, snapshot.version_id, project_id),
                )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-extract the text of selected archived PDF versions.")
    parser.add_argument("--project-id", required=True, type=UUID)
    parser.add_argument("--data-dir", type=Path, help="Data directory. Defaults to WORKBENCH_DATA_DIR from settings.")
    parser.add_argument("--apply", action="store_true", help="Write the inspected repair to SQLite.")
    parser.add_argument("versions", nargs="+", type=UUID)
    args = parser.parse_args()
    data_dir = args.data_dir if args.data_dir is not None else get_settings().workbench_data_dir
    try:
        versions = repair_pdf_text(data_dir, str(args.project_id), [str(version) for version in args.versions], apply=args.apply)
    except (LookupError, OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps({"mode": "apply" if args.apply else "dry-run", "versions": versions}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
