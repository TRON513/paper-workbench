import httpx
from fastapi.testclient import TestClient

import paper_workbench.db as database
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.library_store import LibraryStore
from paper_workbench.method_tree import MethodTreeStore
from paper_workbench.run_store import RunStore
from paper_workbench.worker import Worker
from test_deep_research import forbid_external_request, start_research
from test_workbench import FINAL_BUDGET, PROJECTS, create_project, enqueue, import_pdf, legacy_worker_queue, make_pdf, workbench


def test_rename_keeps_identity_and_deletion_waits_for_active_jobs(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "First")
    other = create_project(api, "Second")
    path = f"{PROJECTS}/{project}"
    assert api.get(f"{PROJECTS}/capabilities").status_code == 200
    assert api.get(path).json() == {
        "id": project, "name": "First", "paper_count": 0, "run_count": 0, "active_run_count": 0,
    }
    assert api.patch(path, json={"name": " "}).status_code == 422
    assert api.patch(path, json={"name": "  Renamed  "}).json() == {"id": project, "name": "Renamed"}

    version = import_pdf(api, project, "one.pdf", make_pdf([FINAL_BUDGET]))
    run = enqueue(api, project, [version["id"]])["id"]
    assert api.get(path).json() == {
        "id": project, "name": "Renamed", "paper_count": 1, "run_count": 1, "active_run_count": 1,
    }
    queued = api.delete(path)
    assert queued.status_code == 409
    assert queued.json()["detail"]["code"] == "project_has_active_runs"

    runs = RunStore(LibraryStore(settings.workbench_data_dir).db)
    claimed = runs.claim("project-delete-test", seconds=60)
    assert claimed is not None and claimed[1]["id"] == run
    assert api.delete(path).status_code == 409
    assert api.post(f"{path}/runs/{run}/cancel").status_code == 200

    started = start_research(api, project)
    assert started.status_code == 202
    deep_path = f"{path}/deep-research/{started.json()['id']}"
    assert api.post(f"{deep_path}/pause").json()["status"] == "paused"
    assert api.delete(path).status_code == 409
    assert api.post(f"{deep_path}/cancel").status_code == 200
    assert api.delete(path).status_code == 204
    assert api.get(path).status_code == 404
    assert api.patch(path, json={"name": "Gone"}).status_code == 404
    assert api.delete(path).status_code == 404
    assert api.get(PROJECTS).json() == [{"id": other, "name": "Second"}]


def test_migrated_delete_cleans_project_data_and_preserves_shared_pdf(tmp_path, monkeypatch) -> None:
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    shared = make_pdf(["2 Method", "We propose Sharedstone to select the most relevant tokens.", FINAL_BUDGET])
    private = make_pdf(["2 Method", "We propose Quartznest to prune visual tokens by attention scores.", FINAL_BUDGET])
    source = dict(server_id="fixture", item_key="SOURCE01", attachment_key="ATTACH01", item_version=1, attachment_version=1)
    with monkeypatch.context() as old_schema:
        old_schema.setattr(database, "MIGRATIONS", database.MIGRATIONS[:14])
        with TestClient(create_app(settings)) as api:
            discarded = create_project(api, "Discarded")
            retained = create_project(api, "Retained")
            path = f"{PROJECTS}/{discarded}"
            first = import_pdf(api, discarded, "first.pdf", shared)
            second = import_pdf(api, discarded, "second.pdf", private)
            keeper = import_pdf(api, retained, "keeper.pdf", shared)
            run = enqueue(api, discarded, [first["id"], second["id"]])["id"]
            deep = start_research(api, discarded).json()["id"]
            start_research(api, retained)
            assert api.post(f"{path}/memories", json={"text": "A project reading note."}).status_code == 201
            library = LibraryStore(tmp_path)
            with library.db.connect() as connection:
                assert connection.execute("PRAGMA user_version").fetchone()[0] == 14
                library._add_zotero_source(connection, second["id"], source)
            MethodTreeStore(library.db).seed(discarded, [
                {"key": "root", "name": "Methods"},
                {"key": "leaf", "parent_key": "root", "name": "Attention", "paper_ids": [second["paper_id"]]},
            ])
            with legacy_worker_queue(library.db), httpx.Client(transport=httpx.MockTransport(forbid_external_request)) as client:
                worker = Worker(settings, client=client, parallelism=1)
                try:
                    for _ in range(3):
                        assert worker.once()
                    assert not worker.once()
                finally:
                    worker.close()
            assert api.get(f"{path}/runs/{run}/report").status_code == 200
            assert api.get(f"{path}/deep-research/{deep}").json()["status"] == "completed"

    with TestClient(create_app(settings)) as api:
        assert api.get(f"{path}/paper-cards", params={"q": "quartznest"}).json()["total"] == 1
        assert api.delete(path).status_code == 204
        assert api.get(f"{path}/runs/{run}/report").status_code == 404
        assert api.get(f"{path}/deep-research/{deep}").status_code == 404
        assert api.get(f"{path}/method-tree").status_code == 404
        assert api.get(f"{path}/memories").status_code == 404
        pdf = f"{PROJECTS}/{retained}/versions/{keeper['id']}/pdf"
        assert api.get(pdf).content == shared
        assert api.get(f"{PROJECTS}/{retained}/paper-cards", params={"q": "sharedstone"}).json()["total"] == 1
        assert not (library.assets / f"{second['sha256']}.pdf").exists()

        with library.db.connect() as connection:
            for table in ("research_runs", "project_memories", "method_tree_nodes", "method_tree_seed_nodes",
                          "method_tree_papers", "paper_card_revisions", "papers", "paper_versions"):
                assert not connection.execute(f"SELECT 1 FROM {table} WHERE project_id = ?", (discarded,)).fetchall()
            for table in ("deep_research_items", "deep_research_jobs", "research_reports", "run_events", "run_steps"):
                assert not connection.execute(f"SELECT 1 FROM {table} WHERE run_id IN (?, ?)", (run, deep)).fetchall()
            assert not connection.execute("SELECT 1 FROM zotero_sources").fetchall()
            assert not connection.execute("PRAGMA foreign_key_check").fetchall()
            assert not connection.execute("SELECT rowid FROM pdf_pages_fts WHERE pdf_pages_fts MATCH 'quartznest'").fetchall()
            connection.execute("INSERT INTO pdf_pages_fts(pdf_pages_fts, rank) VALUES ('integrity-check', 1)")
            assert not connection.execute("SELECT rowid FROM paper_card_fts WHERE paper_card_fts MATCH 'quartznest'").fetchall()
            connection.execute("INSERT INTO paper_card_fts(paper_card_fts) VALUES ('integrity-check')")
        assert api.delete(f"{PROJECTS}/{retained}").status_code == 204
        assert not (library.assets / f"{keeper['sha256']}.pdf").exists()
