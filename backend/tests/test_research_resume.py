import json
from types import SimpleNamespace

import httpx
import pytest

import paper_workbench.run_store as run_store_module
from paper_workbench.worker import LEASE_SECONDS, Worker
from test_workbench import PROJECTS, create_project, enqueue, import_pdf, make_pdf, trace, workbench


class WorkerInterrupted(BaseException):
    pass


def test_worker_resumes_after_durable_research_stage_checkpoint(workbench, monkeypatch) -> None:
    api, settings = workbench
    project = create_project(api, "Restarting research runs")
    versions = [
        import_pdf(api, project, "sparse.pdf", make_pdf(["We propose sparse graph retrieval over document citations."])),
        import_pdf(api, project, "dense.pdf", make_pdf(["We introduce dense retrieval with full passage attention."])),
    ]
    run = enqueue(api, project, [version["id"] for version in versions], skill="paper_discussion", question="Compare retrieval methods")
    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    now = 100.0
    monkeypatch.setattr(run_store_module, "time", SimpleNamespace(time=lambda: now))

    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Offline research should avoid HTTP"))) as client:
        first = Worker(settings, client=client, parallelism=1)
        save_progress = first.runs.save_compare_progress

        def interrupt_after_save(lease, state):
            save_progress(lease, state)
            raise WorkerInterrupted

        monkeypatch.setattr(first.runs, "save_compare_progress", interrupt_after_save)
        try:
            with pytest.raises(WorkerInterrupted):
                first.once()
            with first.library.db.connect() as connection:
                row = connection.execute(
                    "SELECT checkpoint_json FROM run_steps WHERE run_id = ? AND step_id = 'compare'", (run["id"],),
                ).fetchone()
            saved = json.loads(row["checkpoint_json"])["state"]
            assert saved["stages"] == [{"role": "synthesizer", "status": "offline"}]
            assert saved["claims"]
        finally:
            first.close()

        before = api.get(path).json()
        assert before["status"] == "running"
        assert api.get(f"{path}/report").status_code == 404
        now += LEASE_SECONDS + 1
        resumed = Worker(settings, client=client, parallelism=1)
        try:
            assert resumed.once()
            assert not resumed.once()
        finally:
            resumed.close()

    status = api.get(path).json()
    assert status["status"] == "awaiting_review"
    assert status["usage"] == before["usage"]
    assert [step["attempts"] for step in status["steps"]] == [1, 1, 2, 1]
    events = trace(api, path)
    assert [event["type"] for event in events].count("run.resumed") == 1
    actual_stages = [event["payload"] for event in events if event["type"] == "research.stage"]
    assert actual_stages.count({"role": "synthesizer", "status": "running"}) == 1
    assert actual_stages.count({"role": "synthesizer", "status": "offline"}) == 1
    report = api.get(f"{path}/report").json()
    assert report["revision"] == 1
    assert report["research"]["stages"] == [stage for stage in actual_stages if stage["status"] != "running"]
    assert report["research"]["coverage"]["with_evidence"] == 2
