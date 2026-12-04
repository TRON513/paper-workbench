import hashlib
from uuid import uuid4

import pytest

import paper_workbench.db as database
import paper_workbench.library_store as library_store
from paper_workbench.library_store import LibraryStore
from paper_workbench.repair_pdf_text import repair_pdf_text
from test_workbench import make_pdf


def test_repair_upgrades_and_updates_search_index_only_on_apply(tmp_path, monkeypatch):
    original = make_pdf(["Cleansearchtoken"], ["Additional searchable text"])
    sha256 = hashlib.sha256(original).hexdigest()
    paper_id, version_id = str(uuid4()), str(uuid4())
    with monkeypatch.context() as legacy:
        legacy.setattr(database, "MIGRATIONS", database.MIGRATIONS[:12])
        library = LibraryStore(tmp_path)
        project = library.create_project("Pruning")["id"]
        (library.assets / f"{sha256}.pdf").write_bytes(original)
        with library.db.connect() as connection:
            connection.execute(
                "INSERT INTO papers (id, project_id, identity, title) VALUES (?, ?, ?, 'paper')",
                (paper_id, project, f"pdf:{sha256}"),
            )
            connection.execute(
                """INSERT INTO paper_versions (id, project_id, paper_id, sha256, page_count, searchable_pages)
                   VALUES (?, ?, ?, ?, 2, 1)""",
                (version_id, project, paper_id, sha256),
            )
            connection.executemany(
                "INSERT INTO pdf_pages (version_id, page_index, text) VALUES (?, ?, ?)",
                [(version_id, 1, "Duplicateglyphartifact"), (version_id, 2, "")],
            )

    expected = [{
        "version_id": version_id,
        "page_count": 2,
        "changed_pages": [1, 2],
        "searchable_pages": 2,
        "text_revision": 0,
        "proposed_text_revision": 1,
    }]
    assert repair_pdf_text(tmp_path, project, [version_id]) == expected
    with library.db.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 12
        assert connection.execute(
            "SELECT text FROM pdf_pages_fts WHERE pdf_pages_fts MATCH 'duplicateglyphartifact'",
        ).fetchone()[0] == "Duplicateglyphartifact"
    assert repair_pdf_text(tmp_path, project, [version_id], apply=True) == expected

    repaired = library.version(project, version_id)
    assert repaired["text_revision"] == 1
    assert repaired["searchable_pages"] == 2
    assert repaired["sha256"] == sha256
    assert library.pdf(project, version_id).read_bytes() == original
    assert not library.search_passages(project, version_id, "duplicateglyphartifact")
    assert library.search_passages(project, version_id, "cleansearchtoken")[0]["page_index"] == 1
    repeated = repair_pdf_text(tmp_path, project, [version_id], apply=True)
    assert repeated[0]["changed_pages"] == []
    assert repeated[0]["text_revision"] == repeated[0]["proposed_text_revision"] == 1


def test_batch_validation_protects_other_versions(tmp_path, monkeypatch):
    library = LibraryStore(tmp_path)
    project = library.create_project("Pruning")["id"]
    foreign_project = library.create_project("Other")["id"]
    with monkeypatch.context() as legacy:
        legacy.setattr(library_store, "extract_pages", lambda _: ["Duplicateglyphartifact"])
        first, _ = library.import_pdf(project, "one.pdf", make_pdf(["First clean text"]), None, None)
        second, _ = library.import_pdf(project, "two.pdf", make_pdf(["Second clean text"]), None, None)
    foreign, _ = library.import_pdf(foreign_project, "foreign.pdf", make_pdf(["Private text"]), None, None)

    with pytest.raises(LookupError, match="was not found in project"):
        repair_pdf_text(tmp_path, project, [first["id"], foreign["id"]], apply=True)
    library.pdf(project, second["id"]).write_bytes(make_pdf(["Different bytes"]))
    with pytest.raises(ValueError, match="Archived PDF digest changed"):
        repair_pdf_text(tmp_path, project, [first["id"], second["id"]], apply=True)

    assert library.version(project, first["id"])["text_revision"] == 0
    assert library.read_pdf_page(project, first["id"], 1)["text"] == "Duplicateglyphartifact"
