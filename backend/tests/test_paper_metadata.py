import pytest
from fastapi.testclient import TestClient

import paper_workbench.db as database
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from test_workbench import PROJECTS, create_project, import_pdf, make_pdf, workbench

BIBTEX = "@article{retrieval, title={Sparse Graph Retrieval}, doi={10.1234/retrieval}}"
VERSION_ONE = "We propose sparse graph retrieval over document citations."
VERSION_TWO = "We compare graph retrieval and dense attention on document citations."


def test_metadata_is_shared_across_versions_and_scoped_to_project(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Metadata fixture")
    other = create_project(api, "Other fixture")
    original_pdf = make_pdf([VERSION_ONE])
    original = import_pdf(api, project, "first.pdf", original_pdf, BIBTEX)
    foreign = import_pdf(api, other, "first.pdf", original_pdf, BIBTEX)
    assert original["tags"] == foreign["tags"] == []
    assert original["reading_status"] == foreign["reading_status"] == "unread"
    path = f"{PROJECTS}/{project}/papers/{original['paper_id']}"

    response = api.patch(path, json={"tags": [" VLM ", "vlm", "论文", "论文", "剪枝"]})
    expected = {
        "paper_id": original["paper_id"], "tags": ["VLM", "论文", "剪枝"], "reading_status": "unread",
        "title": "Sparse Graph Retrieval", "authors": [], "year": None, "venue": None,
        "doi": "10.1234/retrieval", "arxiv_id": None, "abstract": None, "source_url": None,
        "bibtex_key": "retrieval",
    }
    assert response.status_code == 200 and response.json() == expected
    response = api.patch(path, json={"reading_status": "reading"})
    expected["reading_status"] = "reading"
    assert response.status_code == 200 and response.json() == expected

    current = import_pdf(api, project, "second.pdf", make_pdf([VERSION_TWO]), BIBTEX)
    assert current["id"] != original["id"]
    assert {key: current[key] for key in expected} == expected
    duplicate = api.post(f"{PROJECTS}/{project}/imports", files={"pdf": ("copied.pdf", original_pdf, "application/pdf")})
    assert duplicate.status_code == 200 and not duplicate.json()["created"]
    assert {key: duplicate.json()["version"][key] for key in expected} == expected
    versions = api.get(f"{PROJECTS}/{project}/papers").json()
    assert [version["id"] for version in versions] == [current["id"], original["id"]]
    assert [{key: version[key] for key in expected} for version in versions] == [expected, expected]
    assert api.get(f"{PROJECTS}/{project}/versions/{original['id']}/pdf").content == original_pdf

    foreign_path = f"{PROJECTS}/{other}/papers/{original['paper_id']}"
    assert api.patch(foreign_path, json={"tags": ["outside"]}).status_code == 404
    assert api.get(f"{PROJECTS}/{other}/papers").json() == [foreign]

    response = api.patch(path, json={"tags": [], "reading_status": "read"})
    assert response.status_code == 200
    assert response.json() == {**expected, "tags": [], "reading_status": "read"}


def test_metadata_patch_rejects_invalid_inputs_without_updating(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Metadata validation")
    paper = import_pdf(api, project, "paper.pdf", make_pdf([VERSION_ONE]))
    path = f"{PROJECTS}/{project}/papers/{paper['paper_id']}"
    invalid = [
        {}, {"tags": None}, {"reading_status": None}, {"tags": ["  "]}, {"tags": [123]},
        {"tags": ["vision\nlanguage"]}, {"tags": ["line\u2028separator"]},
        {"tags": ["x" * 41]}, {"tags": [str(index) for index in range(21)]},
        {"reading_status": "finished"}, {"reading_status": "read", "unknown": True},
    ]
    for body in invalid:
        response = api.patch(path, json=body)
        assert response.status_code == 422, response.text
    assert api.get(f"{PROJECTS}/{project}/papers").json() == [paper]


def test_paper_metadata_migration_retains_existing_versions(tmp_path, monkeypatch) -> None:
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    migrations = database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", migrations[:6])
    with TestClient(create_app(settings)) as api:
        project = create_project(api, "Legacy fixture")
        library = api.app.state.library
        with library.db.connect() as connection:
            connection.execute("INSERT INTO papers (id, project_id, identity, title) VALUES (?, ?, 'fixture', 'Legacy Paper')",
                               (project, project))
            connection.execute("""
                INSERT INTO paper_versions (id, project_id, paper_id, sha256, page_count, searchable_pages)
                VALUES (?, ?, ?, 'legacy-hash', 1, 1)
                """, (project, project, project))

    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    with TestClient(create_app(settings)) as api:
        version, = api.get(f"{PROJECTS}/{project}/papers").json()
        assert version["id"] == project and version["sha256"] == "legacy-hash"
        assert version["tags"] == [] and version["reading_status"] == "unread"
        response = api.patch(f"{PROJECTS}/{project}/papers/{project}", json={"reading_status": "reading"})
        assert response.json() == {
            "paper_id": project, "tags": [], "reading_status": "reading",
            "title": "Legacy Paper", "authors": [], "year": None, "venue": None, "doi": None, "arxiv_id": None,
            "abstract": None, "source_url": None, "bibtex_key": None,
        }

    with TestClient(create_app(settings)) as api:
        version, = api.get(f"{PROJECTS}/{project}/papers").json()
        assert version["reading_status"] == "reading"
