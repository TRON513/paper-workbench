import hashlib
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

import paper_workbench.db as database
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.worker import Worker
from test_workbench import PROJECTS, create_project, enqueue, import_pdf, make_pdf, workbench


def bibtex(*, doi="", arxiv="", title="Fixture Paper"):
    return f"""@inproceedings{{fixture,
      title={{{title}}}, author={{Ada Lovelace and {{Research and Learning Lab}}}},
      booktitle={{Example Conference}}, date={{2026-03-05}}, doi={{{doi}}},
      archivePrefix={{arXiv}}, eprint={{{arxiv}}}, abstract={{An experimental abstract.}}
    }}"""


def upload(pdf, bib, token=None):
    return {
        "files": {"pdf": ("fixture.pdf", pdf, "application/pdf"), "bibtex": ("fixture.bib", bib, "text/plain")},
        "data": {"preview_token": token} if token else {},
    }


def test_preview_and_bibliography_edits_persist_across_pdf_versions(workbench):
    api, settings = workbench
    project = create_project(api, "Bibliography")
    base = f"{PROJECTS}/{project}"
    first_pdf = make_pdf(["The original record reports a visual token budget of 64."])
    bibliography = bibtex(doi="https://doi.org/10.1234/EXAMPLE", arxiv="2611.12345v2")
    preview = api.post(f"{base}/imports/preview", **upload(first_pdf, bibliography))
    assert preview.status_code == 200
    assert preview.json()["status"] == "new_paper" and preview.json()["matches"] == []
    assert api.get(f"{base}/papers").json() == []
    assert not list((settings.workbench_data_dir / "pdfs").glob("*.pdf"))
    response = api.post(f"{base}/imports", **upload(first_pdf, bibliography, preview.json()["preview_token"]))
    assert response.status_code == 201, response.text
    first = response.json()["version"]
    assert first["authors"] == ["Ada Lovelace", "Research and Learning Lab"]
    assert (first["year"], first["venue"], first["doi"], first["arxiv_id"], first["abstract"]) == (
        2026, "Example Conference", "10.1234/example", "2611.12345", "An experimental abstract.",
    )

    path = f"{base}/papers/{first['paper_id']}"
    edited = api.patch(path, json={"title": " Revised title ", "authors": [], "abstract": None, "venue": "Edited venue"})
    assert edited.status_code == 200 and edited.json()["title"] == "Revised title"
    assert edited.json()["authors"] == [] and edited.json()["abstract"] is None
    other = create_project(api, "Outside")
    assert api.patch(f"{PROJECTS}/{other}/papers/{first['paper_id']}", json={"year": 2000}).status_code == 404
    for invalid in (
        {"year": "2026"}, {"year": 10000}, {"arxiv_id": "wrong"}, {"doi": "nope"},
        {"source_url": "javascript:1"}, {"source_url": "https://example.org:bad/"},
        {"source_url": "https://example.org:70000/"}, {"authors": ["one\ntwo"]}, {"title": None},
    ):
        assert api.patch(path, json=invalid).status_code == 422
    again = api.post(f"{base}/imports/preview", **upload(first_pdf, bibliography)).json()
    assert again["status"] == "same_pdf" and again["matches"][0]["reasons"] == ["sha256", "doi", "arxiv"]
    updated_pdf = make_pdf(["The second record reports a visual token budget of 32."])
    updated_bib = bibtex(arxiv="2611.12345v3")
    preview = api.post(f"{base}/imports/preview", **upload(updated_pdf, updated_bib)).json()
    assert preview["status"] == "new_version" and preview["matches"] == [
        {"paper_id": first["paper_id"], "title": "Revised title", "reasons": ["arxiv"]},
    ]
    response = api.post(f"{base}/imports", **upload(updated_pdf, updated_bib, preview["preview_token"]))
    assert response.status_code == 201, response.text
    second = response.json()["version"]
    assert second["id"] != first["id"] and second["paper_id"] == first["paper_id"]
    assert second["authors"] == [] and second["abstract"] is None and second["venue"] == "Edited venue"
    assert api.get(f"{base}/versions/{first['id']}/pdf").content == first_pdf


def test_distinct_identifiers_stale_preview_and_conflicts(workbench):
    api, settings = workbench
    project = create_project(api, "Conflicts")
    base = f"{PROJECTS}/{project}"
    first_bib = bibtex(doi="10.1234/first", arxiv="2611.12345")
    second_bib = bibtex(doi="10.1234/second", arxiv="2611.12346")
    first_pdf, second_pdf, new_pdf = [make_pdf([f"Independent PDF {index}."]) for index in range(3)]
    first = import_pdf(api, project, "first.pdf", first_pdf, first_bib)
    second = import_pdf(api, project, "second.pdf", second_pdf, second_bib)
    assert first["title"] == second["title"] and first["paper_id"] != second["paper_id"]
    for pdf, conflict_bib, expected_ids in (
        (new_pdf, bibtex(doi="10.1234/first", arxiv="2611.12346"), {first["paper_id"], second["paper_id"]}),
        (new_pdf, bibtex(doi="10.1234/different", arxiv="2611.12345"), {first["paper_id"]}),
        (first_pdf, bibtex(doi="10.1234/different"), {first["paper_id"]}),
    ):
        preview = api.post(f"{base}/imports/preview", **upload(pdf, conflict_bib)).json()
        assert preview["status"] == "conflict" and "preview_token" not in preview
        assert {match["paper_id"] for match in preview["matches"]} == expected_ids
        conflict = api.post(f"{base}/imports", **upload(pdf, conflict_bib))
        assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "paper_identity_conflict"
    path = f"{base}/papers/{first['paper_id']}"
    assert api.patch(path, json={"doi": "doi: 10.1234/SECOND"}).status_code == 409
    preview = api.post(f"{base}/imports/preview", **upload(new_pdf, first_bib)).json()
    assert preview["status"] == "new_version"
    assert api.patch(path, json={"doi": "10.1234/updated"}).status_code == 200
    stale = api.post(f"{base}/imports", **upload(new_pdf, first_bib, preview["preview_token"]))
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "paper_preview_stale"
    assert not (settings.workbench_data_dir / "pdfs" / f"{hashlib.sha256(new_pdf).hexdigest()}.pdf").exists()
    assert len(api.get(f"{base}/papers").json()) == 2


def test_arxiv_doi_and_explicit_ids_share_identity_and_cannot_disagree(workbench):
    api, _ = workbench
    project = create_project(api, "ArXiv DOI aliases")
    base = f"{PROJECTS}/{project}"
    original = import_pdf(api, project, "paper.pdf", make_pdf(["A beginning."]), bibtex(arxiv="2611.12345"))
    other = import_pdf(api, project, "other.pdf", make_pdf(["Another one."]), bibtex(arxiv="2611.12346"))
    original_path = f"{base}/papers/{original['paper_id']}"
    other_path = f"{base}/papers/{other['paper_id']}"
    assert api.patch(original_path, json={"doi": "10.48550/arXiv.2611.12346"}).status_code == 409
    assert api.patch(other_path, json={
        "doi": "10.48550/arXiv.2611.12345", "arxiv_id": None,
    }).status_code == 409
    updated = api.patch(original_path, json={"doi": "10.48550/arXiv.2611.12345", "arxiv_id": None})
    assert updated.status_code == 200 and updated.json()["arxiv_id"] is None
    preview_path = f"{base}/imports/preview"
    next_pdf = make_pdf(["The archived author manuscript."])
    invalid = bibtex(doi="10.48550/arXiv.2611.12345", arxiv="2611.12346")
    assert api.post(preview_path, **upload(next_pdf, invalid)).status_code == 422
    assert api.post(f"{base}/imports", **upload(next_pdf, invalid)).status_code == 422
    valid = bibtex(arxiv="2611.12345v3")
    preview = api.post(preview_path, **upload(next_pdf, valid)).json()
    assert preview["status"] == "new_version" and preview["matches"][0]["paper_id"] == original["paper_id"]
    response = api.post(f"{base}/imports", **upload(next_pdf, valid, preview["preview_token"]))
    assert response.status_code == 201 and response.json()["version"]["arxiv_id"] is None


def test_bibliographic_edits_leave_published_report_snapshots_and_pdf_anchors(workbench):
    api, settings = workbench
    project = create_project(api, "Reports")
    base = f"{PROJECTS}/{project}"
    paper = import_pdf(api, project, "before.pdf", make_pdf(["Final visual tokens: 64."]), bibtex(doi="10.1234/first"))
    run = enqueue(api, project, [paper["id"]])
    run_path = f"{base}/runs/{run['id']}"
    with httpx.Client() as client:
        worker = Worker(settings, client=client)
        try:
            assert worker.once()
        finally:
            worker.close()
    draft = api.get(f"{run_path}/report").json()
    assert draft["papers"][0]["version"]["title"] == paper["title"]
    assert "doi" not in draft["papers"][0]["version"]
    edited = api.patch(f"{base}/papers/{paper['paper_id']}", json={"title": "Updated title", "doi": None})
    assert edited.status_code == 200
    assert api.get(f"{run_path}/report", params={"revision": 1}).json() == draft
    assert api.get(f"{base}/versions/{paper['id']}/pages/1").json()["text"] == "Final visual tokens: 64."


def test_bibliography_migration_backfills_without_collapsing_legacy_rows(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    migrations = database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", migrations[:7])
    with TestClient(create_app(settings)) as api:
        project = create_project(api, "Legacy metadata")
        first, second = str(uuid4()), str(uuid4())
        with api.app.state.library.db.connect() as connection:
            for paper, identity, url in (
                (first, "doi:10.1234/FIXTURE", "https://arxiv.org/pdf/2611.11111v3.pdf"),
                (second, "zotero:fixture:item", "https://doi.org/10.1234/Fixture"),
            ):
                connection.execute(
                    "INSERT INTO papers (id, project_id, identity, title, source_url) VALUES (?, ?, ?, ?, ?)",
                    (paper, project, identity, "Legacy", url),
                )
                connection.execute(
                    """INSERT INTO paper_versions (id, project_id, paper_id, sha256, page_count, searchable_pages)
                       VALUES (?, ?, ?, ?, 1, 1)""",
                    (paper, project, paper, f"legacy-{paper}"),
                )
    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    with TestClient(create_app(settings)) as api:
        base = f"{PROJECTS}/{project}"
        versions = {version["paper_id"]: version for version in api.get(f"{base}/papers").json()}
        assert list(versions) == [second, first]
        assert versions[first]["doi"] == versions[second]["doi"] == "10.1234/fixture"
        assert versions[first]["arxiv_id"] == "2611.11111"
        preview = api.post(f"{base}/imports/preview", **upload(
            make_pdf(["A third PDF with an existing DOI."]), bibtex(doi="10.1234/fixture"),
        )).json()
        assert preview["status"] == "conflict"
        assert {match["paper_id"] for match in preview["matches"]} == {first, second}
