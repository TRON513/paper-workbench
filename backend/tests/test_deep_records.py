import json
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

import paper_workbench.db as database
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.worker import Worker
from test_workbench import PROJECTS, create_project, enqueue, import_pdf, legacy_worker_queue, make_pdf, workbench


def test_deep_record_management_preserves_frozen_papers_and_reports(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Research history")
    paper = import_pdf(api, project, "study.pdf", make_pdf([
        "2 Method", "We introduce an attention-based selector that prunes visual tokens.",
    ]))
    project_path = f"{PROJECTS}/{project}"
    base = project_path + "/deep-research"
    question = "What mechanisms choose visual tokens?"
    payload = {"model_profile": "offline", "question": question}
    headers = {"Idempotency-Key": "original-question"}

    started = api.post(base, json=payload, headers=headers)
    assert started.status_code == 202, started.text
    created = started.json()
    path = f"{base}/{created['id']}"
    assert created["title"] == question
    assert created["archived_at"] is None
    assert api.delete(path).status_code == 409
    assert api.post(path + "/pause").status_code == 200
    assert api.delete(path).status_code == 409
    assert api.post(path + "/resume").status_code == 200

    for title in (" ", "first\nnext", "X" * 241, None):
        assert api.patch(path, json={"title": title}).status_code == 422
    assert api.patch(path, json={"title": "Valid title", "question": "Changed"}).status_code == 422
    renamed = api.patch(path, json={"title": "  视觉剪枝综述  "})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "视觉剪枝综述"
    assert renamed.json()["question"] == question
    assert api.post(base, json=payload, headers=headers).json()["title"] == "视觉剪枝综述"

    with httpx.Client() as client:
        worker = Worker(settings, client=client, parallelism=1)
        try:
            assert worker.once()
        finally:
            worker.close()

    completed = api.get(path).json()
    assert completed["status"] == "completed"
    assert completed["result"]["sections"]
    papers = api.get(path + "/papers").json()["items"]
    card_id = papers[0]["card_id"]
    assert papers[0]["version_id"] == paper["id"]
    assert api.get(f"{project_path}/paper-cards/{card_id}").status_code == 200

    second = api.post(base, json={**payload, "question": "Which experiment tests the distinction?"})
    assert second.status_code == 202, second.text
    second_id = second.json()["id"]
    assert [item["id"] for item in api.get(base, params={"limit": 1}).json()] == [second_id]
    assert [item["id"] for item in api.get(base, params={"limit": 1, "offset": 1}).json()] == [created["id"]]

    archived = api.delete(path)
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived_at"] > 0
    assert api.delete(path).json() == archived.json()
    assert api.post(base, json=payload, headers=headers).json()["archived_at"] == archived.json()["archived_at"]
    assert [item["id"] for item in api.get(base).json()] == [second_id]
    all_records = api.get(base, params={"include_archived": "true"}).json()
    assert [item["id"] for item in all_records] == [second_id, created["id"]]
    assert api.get(path).json()["result"] == completed["result"]
    assert api.get(path + "/papers").json()["items"] == papers
    assert api.get(path + "/export/md").status_code == 200
    assert api.get(f"{project_path}/paper-cards/{card_id}").status_code == 200
    assert api.post(path + "/resume").status_code == 409

    restored = api.post(path + "/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json() == completed
    assert api.post(path + "/restore").json() == restored.json()
    assert [item["id"] for item in api.get(base).json()] == [second_id, created["id"]]

    with api.app.state.library.db.connect() as connection:
        events = connection.execute(
            "SELECT type FROM run_events WHERE run_id = ? ORDER BY seq", (created["id"],),
        )
        record_events = [row["type"] for row in events if row["type"] in {"deep.renamed", "deep.archived", "deep.restored"}]
    assert record_events == ["deep.renamed", "deep.archived", "deep.restored"]


def test_deep_record_mutations_do_not_cross_project_or_job_boundaries(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Owner")
    other = create_project(api, "Different project")
    version = import_pdf(api, project, "owner.pdf", make_pdf(["We design a visual token pruning strategy."]))
    standard = enqueue(api, project, [version["id"]])
    deep = api.post(f"{PROJECTS}/{project}/deep-research", json={"question": "Test scope", "model_profile": "offline"}).json()
    paths = [f"{PROJECTS}/{other}/deep-research/{deep['id']}", f"{PROJECTS}/{project}/deep-research/{standard['id']}"]
    for path in paths:
        assert api.patch(path, json={"title": "Private"}).status_code == 404
        assert api.delete(path).status_code == 404
        assert api.delete(path + "/history").status_code == 404
        assert api.post(path + "/restore").status_code == 404
        assert api.post(path + "/reanalyze").status_code == 404
    assert api.get(f"{PROJECTS}/{other}/deep-research", params={"include_archived": "true"}).json() == []


def test_reanalyzing_an_archived_record_preserves_its_pdf_scope(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Frozen versions")
    citation = "@article{v, title={Visual selector}, doi={10.1234/selector}}"
    original = import_pdf(api, project, "original.pdf", make_pdf(["We prune visual tokens."]), citation)
    other = import_pdf(api, project, "other.pdf", make_pdf(["We introduce a different pruning mechanism."]))
    base = f"{PROJECTS}/{project}/deep-research"
    question = "Compare visual pruning mechanisms."
    created = api.post(base, json={"question": question, "model_profile": "offline"})
    assert created.status_code == 202, created.text
    path = f"{base}/{created.json()['id']}"
    assert api.post(path + "/cancel").status_code == 200
    assert api.delete(path).status_code == 200
    newer = import_pdf(api, project, "revised.pdf", make_pdf(["We revised visual pruning."]), citation)
    assert newer["paper_id"] == original["paper_id"] and newer["id"] != original["id"]

    headers = {"Idempotency-Key": "new-analysis"}
    local = {"model_profile": "local"}
    rerun = api.post(path + "/reanalyze", headers=headers, json=local)
    assert rerun.status_code == 202, rerun.text
    result = rerun.json()
    assert result["model_profile"] == "local" and result["question"] == question
    assert result["archived_at"] is None and result["id"] != created.json()["id"]
    versions = api.get(f"{base}/{result['id']}/papers").json()["items"]
    assert [item["version_id"] for item in versions] == [other["id"], original["id"]]
    assert api.post(path + "/reanalyze", headers=headers, json=local).json()["id"] == result["id"]
    assert api.post(path + "/reanalyze", json={**local, "version_id": newer["id"]}).status_code == 404
    assert api.post(path + "/reanalyze", json={"model_profile": "offline"}).status_code == 422
    assert api.post(path + "/reanalyze", json={**local, "version_id": original["id"]}, headers=headers).status_code == 409
    single = api.post(path + "/reanalyze", json={**local, "version_id": original["id"]})
    assert single.status_code == 202, single.text
    assert single.json()["progress"]["total"] == 1
    versions = api.get(f"{base}/{single.json()['id']}/papers").json()["items"]
    assert [item["version_id"] for item in versions] == [original["id"]]


def test_v9_deep_record_can_be_renamed_and_archived_after_migration(tmp_path, monkeypatch) -> None:
    migrations = database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", migrations[:9])
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    run_id = str(uuid4())
    question = "Legacy deep research question"
    with TestClient(create_app(settings)) as api:
        project = create_project(api, "Existing project")
        with api.app.state.library.db.connect() as connection:
            connection.execute(
                """INSERT INTO research_runs
                   (id, project_id, request_json, model_label, memory_json, status, created_at, updated_at, job_kind)
                   VALUES (?, ?, ?, 'offline', '[]', 'completed', 0, 10, 'deep_research')""",
                (run_id, project, json.dumps({"question": question, "model_profile": "offline"})),
            )
            connection.execute(
                "INSERT INTO deep_research_jobs (run_id, result_json) VALUES (?, ?)",
                (run_id, '{"legacy": true}'),
            )

    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    with TestClient(create_app(settings)) as api:
        path = f"{PROJECTS}/{project}/deep-research/{run_id}"
        migrated = api.get(path).json()
        assert migrated["title"] == question
        assert migrated["result"] == {"legacy": True}
        renamed = api.patch(path, json={"title": "旧报告"})
        assert renamed.status_code == 200, renamed.text
        archived = api.delete(path)
        assert archived.status_code == 200, archived.text
        assert archived.json()["result"] == migrated["result"]
        with api.app.state.library.db.connect() as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == len(migrations)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_delete_deep_history_preserves_migrated_card_and_its_other_run(tmp_path, monkeypatch) -> None:
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    payload = {"question": "Compare visual token selectors.", "model_profile": "offline"}
    original_pdf = make_pdf(["2 Method", "We propose Needlepoint, which selects visual tokens using attention scores."])
    with monkeypatch.context() as legacy:
        legacy.setattr(database, "MIGRATIONS", database.MIGRATIONS[:13])
        with TestClient(create_app(settings)) as api:
            project = create_project(api, "Deletion migration")
            project_path = f"{PROJECTS}/{project}"
            base = f"{project_path}/deep-research"
            version = import_pdf(api, project, "needlepoint.pdf", original_pdf)
            first_id = api.post(base, json=payload).json()["id"]
            first = f"{base}/{first_id}"
            with legacy_worker_queue(api.app.state.library.db), httpx.Client() as client:
                worker = Worker(settings, client=client, parallelism=1)
                try:
                    assert worker.once()
                    second_id = api.post(base, json=payload).json()["id"]
                    assert worker.once()
                finally:
                    worker.close()
            second = f"{base}/{second_id}"
            assert api.get(first).json()["status"] == "completed"
            second_before = api.get(second).json()
            assert second_before["status"] == "completed"
            second_items = api.get(second + "/papers").json()["items"]
            card_id = api.get(first + "/papers").json()["items"][0]["card_id"]
            assert second_items[0]["card_id"] == card_id and second_items[0]["status"] == "reused"
            assert api.delete(first).status_code == 200
            with api.app.state.library.db.connect() as connection:
                card_rowid = connection.execute(
                    "SELECT rowid FROM paper_card_revisions WHERE id = ?", (card_id,),
                ).fetchone()[0]

    with TestClient(create_app(settings)) as api:
        card_path = f"{project_path}/paper-cards/{card_id}"
        card_before = api.get(card_path).json()
        result = api.delete(first + "/history")
        assert result.status_code == 204 and result.content == b""
        assert api.delete(first + "/history").status_code == 404
        assert api.get(first).status_code == 404
        assert api.get(first + "/papers").status_code == 404
        assert api.get(first + "/export/md").status_code == 404
        assert api.post(first + "/restore").status_code == 404
        assert [row["id"] for row in api.get(base, params={"include_archived": True}).json()] == [second_id]
        assert api.get(second).json() == second_before
        assert api.get(second + "/papers").json()["items"] == second_items
        assert api.get(card_path).json() == card_before
        cards = api.get(f"{project_path}/paper-cards", params={"q": "Needlepoint"}).json()
        assert [row["id"] for row in cards["items"]] == [card_id]
        assert api.get(f"{project_path}/versions/{version['id']}/pdf").content == original_pdf
        with api.app.state.library.db.connect() as connection:
            for table in ("deep_research_items", "deep_research_jobs", "run_events", "research_reports", "run_steps"):
                assert connection.execute(f"SELECT count(*) FROM {table} WHERE run_id = ?", (first_id,)).fetchone()[0] == 0
            assert connection.execute("SELECT 1 FROM research_runs WHERE id = ?", (first_id,)).fetchone() is None
            assert tuple(connection.execute(
                "SELECT rowid, run_id FROM paper_card_revisions WHERE id = ?", (card_id,),
            ).fetchone()) == (card_rowid, None)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cannot_delete_active_deep_history_until_cancelled(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Active history")
    import_pdf(api, project, "study.pdf", make_pdf(["We design a visual token pruning strategy."]))
    base = f"{PROJECTS}/{project}/deep-research"
    started = api.post(base, json={"question": "Compare the methods.", "model_profile": "offline"})
    assert started.status_code == 202, started.text
    run_id = started.json()["id"]
    path = f"{base}/{run_id}"

    def assert_active(state):
        assert api.get(path).json()["status"] == state
        result = api.delete(path + "/history")
        assert result.status_code == 409
        assert result.json()["detail"] == "Finish or cancel the task before deleting it."

    assert_active("queued")
    assert api.post(path + "/pause").status_code == 200
    assert_active("paused")
    assert api.post(path + "/resume").status_code == 200
    claimed = api.app.state.workbench_runs.claim("test-worker", 30)
    assert claimed is not None and claimed[0].run_id == run_id
    assert_active("running")
    assert api.post(path + "/cancel").status_code == 200
    assert api.delete(path + "/history").status_code == 204
    assert api.get(base).json() == []
