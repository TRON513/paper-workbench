from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

import paper_workbench.run_store as run_store_module
from paper_workbench.worker import LEASE_SECONDS, Worker
from test_workbench import PROJECTS, create_project, enqueue, import_pdf, make_pdf, workbench


class WorkerInterrupted(BaseException):
    pass


def start_research(api, project, *, key=None, **options):
    payload = {"question": "Compare visual token pruning mechanisms.", "model_profile": "offline", **options}
    headers = {"Idempotency-Key": key} if key is not None else {}
    return api.post(f"{PROJECTS}/{project}/deep-research", json=payload, headers=headers)


def checkpointed_papers(api, path, **params):
    response = api.get(f"{path}/papers", params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def forbid_external_request(request):
    pytest.fail(f"Offline research sent an external HTTP request to {request.url.host}")


def test_large_frozen_scope_resumes_and_reuses_paper_card_revisions(workbench, monkeypatch) -> None:
    api, settings = workbench
    project = create_project(api, "Visual token corpus")
    base = f"{PROJECTS}/{project}"
    method = "We propose Needlepoint, which prunes visual tokens after layer 2 using attention scores."
    bibtex = "@article{needlepoint, title={Reference Visual Pruning}, doi={10.1234/needlepoint}}"
    original_pdf = make_pdf(["1 Introduction", "The compute cost is a bottleneck."], ["2 Method", method])
    original = import_pdf(api, project, "reference.pdf", original_pdf, bibtex)
    docket = [original]
    for number in range(64):
        docket.append(import_pdf(api, project, f"pruning-{number}.pdf", make_pdf([
            "2 Method", f"We propose variant {number}, which prunes visual tokens after decoder layers.",
        ])))
    expected_ids = [version["id"] for version in reversed(docket)]
    started = start_research(api, project, key="freeze-library")
    assert started.status_code == 202, started.text
    first_job = started.json()
    path = f"{base}/deep-research/{first_job['id']}"
    assert first_job["progress"]["total"] == 65
    assert first_job["progress"]["total_pages"] == 66
    head = checkpointed_papers(api, path, limit=50)
    tail = checkpointed_papers(api, path, limit=50, offset=50)
    assert [item["version_id"] for item in head + tail] == expected_ids

    revised = import_pdf(api, project, "reference-revised.pdf", make_pdf(["2 Method", "We design a revised selector."]), bibtex)
    assert revised["paper_id"] == original["paper_id"]
    assert revised["id"] != original["id"]
    late = import_pdf(api, project, "late.pdf", make_pdf(["We introduce another visual token pruning technique."]))
    assert start_research(api, project, key="freeze-library").json()["id"] == first_job["id"]
    assert start_research(api, project, key="freeze-library", question="Changing the question conflicts.").status_code == 409
    assert [item["version_id"] for item in checkpointed_papers(api, path, limit=100)] == expected_ids

    now = 100.0
    monkeypatch.setattr(run_store_module, "time", SimpleNamespace(time=lambda: now))
    with httpx.Client(transport=httpx.MockTransport(forbid_external_request)) as client:
        first = Worker(settings, client=client, parallelism=1)

        def interrupt(version_id):
            assert version_id == expected_ids[0]
            raise WorkerInterrupted

        try:
            with pytest.raises(WorkerInterrupted):
                first.once(after_checkpoint=interrupt)
        finally:
            first.close()
        after_crash = api.get(path).json()
        assert after_crash["status"] == "running"
        assert after_crash["progress"]["completed"] == 1
        assert after_crash["result"] is None
        first_card = checkpointed_papers(api, path, limit=1)[0]["card_id"]
        assert first_card

        resumed = Worker(settings, client=client, parallelism=1)
        try:
            assert not resumed.once()
            now += LEASE_SECONDS + 1

            def pause(version_id):
                assert version_id == expected_ids[1]
                response = api.post(f"{path}/pause")
                assert response.status_code == 200, response.text

            assert resumed.once(after_checkpoint=pause)
            paused = api.get(path).json()
            assert paused["status"] == "paused"
            assert paused["progress"]["completed"] == 2
            assert not resumed.once()
            assert api.get(path).json()["progress"] == paused["progress"]
            response = api.post(f"{path}/resume")
            assert response.status_code == 200 and response.json()["status"] == "queued"

            for _ in expected_ids:
                if not resumed.once():
                    break
            assert not resumed.once()

            completed = api.get(path).json()
            assert completed["status"] == "completed"
            assert completed["model_calls"] == 0
            assert completed["progress"] == {
                "total": 65, "completed": 65, "reused": 0, "failed": 0,
                "scanned_pages": 66, "model_pages": 0, "total_pages": 66,
            }
            finished = checkpointed_papers(api, path, limit=100)
            card_ids = [item["card_id"] for item in finished]
            assert all(item["status"] == "completed" for item in finished)
            assert len(set(card_ids)) == len(card_ids) and card_ids[0] == first_card
            assert set(completed["result"]["card_titles"]) == set(card_ids)
            assert completed["result"]["narrative_status"] == "evidence_only"

            search = api.get(f"{base}/paper-cards", params={"q": "Needlepoint"}).json()
            assert search["total"] == 1
            card, = search["items"]
            assert card["version_id"] == original["id"] and card["sha256"] == original["sha256"]
            evidence = next(field["evidence"][0] for field in card["fields"] if field["field"] == "method")
            assert evidence["page"] == 2 and evidence["quote"] == method
            pdf_path = f"{base}/versions/{original['id']}/pdf"
            assert evidence["pdf_path"] == f"{pdf_path}#page=2"
            assert api.get(pdf_path).content == original_pdf
            assert api.get(f"{base}/paper-cards/{card['id']}").json() == card
            chinese_term = api.get(f"{base}/paper-cards", params={"q": "剪枝", "limit": 1}).json()
            assert chinese_term["total"] == 65 and len(chinese_term["items"]) == 1

            rerun = start_research(api, project, version_ids=[original["id"], late["id"]])
            assert rerun.status_code == 202, rerun.text
            rerun_path = f"{base}/deep-research/{rerun.json()['id']}"
            assert resumed.once()
            assert not resumed.once()
            assert api.get(rerun_path).json()["progress"]["reused"] == 1
            reused, fresh = checkpointed_papers(api, rerun_path)
            assert (reused["version_id"], reused["status"], reused["card_id"]) == (original["id"], "reused", card["id"])
            assert (fresh["version_id"], fresh["status"]) == (late["id"], "completed")
            with resumed.library.db.connect() as connection:
                revisions = connection.execute(
                    "SELECT count(*) FROM paper_card_revisions WHERE project_id = ?", (project,),
                ).fetchone()[0]
            assert revisions == 66
        finally:
            resumed.close()


def test_deep_research_and_standard_run_routes_keep_project_and_job_boundaries(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Deep research project")
    other = create_project(api, "Independent project")
    base = f"{PROJECTS}/{project}"
    other_base = f"{PROJECTS}/{other}"
    origin = import_pdf(api, project, "local.pdf", make_pdf(["We propose pruning visual tokens."]))
    foreign = import_pdf(api, other, "foreign.pdf", make_pdf(["We design a private retrieval method."]))

    assert start_research(api, str(uuid4())).status_code == 404
    assert start_research(api, other, version_ids=[origin["id"]]).status_code == 404
    assert start_research(api, project, version_ids=[origin["id"], foreign["id"]]).status_code == 404
    assert start_research(api, project, version_ids=[origin["id"], origin["id"]]).status_code == 422
    assert start_research(api, project, version_ids=[]).status_code == 422
    deep_response = start_research(api, project, key="deep-key")
    assert deep_response.status_code == 202, deep_response.text
    deep_id = deep_response.json()["id"]
    run = enqueue(api, project, [origin["id"]], key="standard-key")
    standard_id = run["id"]
    assert start_research(api, project, key="standard-key").status_code == 409
    collision = api.post(f"{base}/runs", headers={"Idempotency-Key": "deep-key"},
                         json={"question": "Compare visual token pruning mechanisms.", "version_ids": [origin["id"]]})
    assert collision.status_code == 409

    assert [item["id"] for item in api.get(f"{base}/deep-research").json()] == [deep_id]
    assert [item["id"] for item in api.get(f"{base}/runs").json()] == [standard_id]
    assert api.get(f"{base}/deep-research/{standard_id}").status_code == 404
    assert api.post(f"{base}/deep-research/{standard_id}/cancel").status_code == 404
    for suffix in ("", "/events", "/report", "/revisions"):
        assert api.get(f"{base}/runs/{deep_id}{suffix}").status_code == 404
    assert api.post(f"{base}/runs/{deep_id}/cancel").status_code == 404
    assert api.get(f"{other_base}/deep-research/{deep_id}").status_code == 404
    assert api.get(f"{other_base}/deep-research/{deep_id}/papers").status_code == 404
    assert api.post(f"{other_base}/deep-research/{deep_id}/pause").status_code == 404

    with httpx.Client(transport=httpx.MockTransport(forbid_external_request)) as client:
        worker = Worker(settings, client=client, parallelism=1)
        try:
            assert worker.once()
            assert worker.once()
            assert not worker.once()
        finally:
            worker.close()
    assert api.get(f"{base}/runs/{standard_id}").json()["status"] == "awaiting_review"
    assert api.get(f"{base}/deep-research/{deep_id}").json()["status"] == "completed"
    card, = api.get(f"{base}/paper-cards").json()["items"]
    assert api.get(f"{other_base}/paper-cards").json() == {"items": [], "total": 0}
    assert api.get(f"{other_base}/paper-cards/{card['id']}").status_code == 404
