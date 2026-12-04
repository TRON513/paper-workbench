import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import paper_workbench.db as database
import paper_workbench.run_store as run_store_module
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.contracts import FollowUpScope, RunRequest
from paper_workbench.run_store import Conflict, LeaseLost
from test_workbench import create_project, enqueue, import_pdf, make_pdf, workbench


def test_verification_uses_completed_compare_checkpoint_and_active_lease(workbench, monkeypatch) -> None:
    api, _ = workbench
    project = create_project(api, "Verification schedule")
    paper = import_pdf(api, project, "fixture.pdf", make_pdf(["We propose graph retrieval."]))
    run = enqueue(api, project, [paper["id"]])
    collect, compare, verify = [step["step_id"] for step in run["steps"]]
    assert verify == "verify" and run["steps"][-1]["dependencies"] == [compare]
    store = api.app.state.workbench_runs
    now = 100.0
    monkeypatch.setattr(run_store_module, "time", SimpleNamespace(time=lambda: now))

    prior_lease, _ = store.claim("prior", 3)
    with pytest.raises(Conflict, match="before verifying"):
        store.start_step(prior_lease, verify)
    store.start_step(prior_lease, collect)
    store.checkpoint(prior_lease, collect, {"version": paper, "fields": {}})
    store.start_step(prior_lease, compare)
    report = {"papers": [{"version": paper, "fields": {}}]}
    store.checkpoint(prior_lease, compare, report)
    store.start_step(prior_lease, verify)
    with pytest.raises(Conflict, match="verification result"):
        store.publish(prior_lease, report)

    now += 4
    active_lease, recovered = store.claim("active", 3)
    steps = {step["step_id"]: step for step in recovered["steps"]}
    assert steps[compare]["status"] == "completed" and "papers" in steps[compare]["checkpoint_json"]
    assert steps[verify]["status"] == "pending"
    result = {**report, "verification": {"status": "passed"}}
    with pytest.raises(LeaseLost):
        store.publish(prior_lease, result)
    store.start_step(active_lease, verify)
    store.publish(active_lease, result)
    assert store.report(project, run["id"])["verification"] == result["verification"]

    scope = FollowUpScope(version_ids=[paper["id"]])
    store.save_review(project, run["id"], 1, None, "Check precision", scope=scope)
    later_lease, follow_up = store.claim("follow-up", 3)
    steps = {step["step_id"]: step for step in follow_up["steps"]}
    assert all(steps[step]["status"] == "pending" and steps[step]["checkpoint_json"] is None for step in (compare, verify))
    store.start_step(later_lease, compare)
    store.checkpoint(later_lease, compare, report)
    store.start_step(later_lease, verify)
    assert store.cancel(project, run["id"])["status"] == "cancelled"
    with pytest.raises(LeaseLost):
        store.publish(later_lease, result)
    assert [item["revision"] for item in store.revisions(project, run["id"])] == [1]


def test_v5_running_steps_survive_migration_and_gain_verification(tmp_path, monkeypatch) -> None:
    migrations = database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", migrations[:5])
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    with TestClient(create_app(settings)) as api:
        project = create_project(api, "Existing database")
        store = api.app.state.workbench_runs
        with store.db.connect() as connection:
            connection.execute(
                "INSERT INTO papers (id, project_id, identity, title) VALUES (?, ?, 'fixture', 'Legacy Paper')",
                (project, project),
            )
            connection.execute(
                """INSERT INTO paper_versions (id, project_id, paper_id, sha256, page_count, searchable_pages)
                   VALUES (?, ?, ?, 'legacy-hash', 1, 1)""",
                (project, project, project),
            )
        # Seed v5 queue state using only columns and steps that existed in v5.
        request = RunRequest.model_validate({"question": "Compare visual token budgets", "version_ids": [project]})
        run = {"id": project}
        old_steps = [f"collect:{project}", "compare"]
        with store.db.connect() as connection:
            connection.execute(
                """INSERT INTO research_runs
                   (id, project_id, request_json, model_label, memory_json, status, created_at, updated_at,
                    lease_owner, lease_epoch, lease_until)
                   VALUES (?, ?, ?, 'offline-rules-v1', '[]', 'running', 0, 0, 'old-worker', 1, 0)""",
                (project, project, request.model_dump_json()),
            )
            connection.execute(
                """INSERT INTO run_steps (run_id, step_id, kind, version_id, deps_json)
                   VALUES (?, ?, 'collect', ?, '[]')""", (project, f"collect:{project}", project),
            )
            connection.execute(
                """INSERT INTO run_steps (run_id, step_id, kind, deps_json, status, attempts, checkpoint_json)
                   VALUES (?, 'compare', 'compare', '[]', 'running', 1, '{"preserved": true}')""", (project,),
            )

    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    with TestClient(create_app(settings)) as api:
        store = api.app.state.workbench_runs
        with store.db.connect() as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == len(migrations)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO run_steps(run_id, step_id, kind, deps_json) VALUES (?, 'unknown', 'unknown', '[]')",
                    (run["id"],),
                )
        _, recovered = store.claim("new-worker", 30)
        assert [step["step_id"] for step in recovered["steps"]] == [*old_steps, "verify"]
        compare = recovered["steps"][1]
        assert compare["status"] == "pending" and compare["attempts"] == 1
        assert compare["checkpoint_json"] == '{"preserved": true}'
