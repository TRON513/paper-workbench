from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
import yaml

from paper_workbench.worker import Worker
from test_workbench import PROJECTS, create_project, enqueue, import_pdf, make_pdf, trace, workbench


QUESTION = "What evidence supports the use of sparse graph retrieval in scientific literature search?"
OLD_METHOD = "We propose a sparse graph retrieval method that ranks scientific citations."
CURRENT_METHOD = "We propose a dense graph retrieval method that reranks cited passages."


def offline_worker(settings) -> None:
    def deny_model(_request):
        pytest.fail("Offline research must avoid model requests")

    with httpx.Client(transport=httpx.MockTransport(deny_model)) as client:
        worker = Worker(settings, client=client)
        try:
            assert worker.once()
        finally:
            worker.close()


def evidence_cells(report: dict) -> dict:
    return {
        cell["evidence"]["id"]: cell["evidence"]
        for paper in report["papers"]
        for cell in paper["fields"].values()
        if "evidence" in cell
    }


def cited_ids(research: dict) -> set[str]:
    return {
        evidence_id
        for section in research["sections"]
        for item in section["items"]
        for evidence_id in item["evidence_ids"]
    }


def test_new_run_defaults_to_general_paper_review(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "General paper review")
    paper = import_pdf(api, project, "graph.pdf", make_pdf([CURRENT_METHOD]))
    base = f"{PROJECTS}/{project}/runs"
    response = api.post(base, json={"question": QUESTION, "version_ids": [paper["id"]]})
    assert response.status_code == 202, response.text
    run = response.json()
    assert run["request"]["skill"] == "paper_review"
    offline_worker(settings)
    report = api.get(f"{base}/{run['id']}/report").json()
    assert report["skill"] == "paper_review"
    assert "method" in report["papers"][0]["fields"]
    assert "budget" not in report["papers"][0]["fields"]


def test_research_run_selection_validation_and_project_scope(workbench) -> None:
    api, _settings = workbench
    project = create_project(api, "Research selection")
    separate = create_project(api, "Separate paper library")
    paper = import_pdf(api, project, "graph.pdf", make_pdf([OLD_METHOD]))
    foreign = import_pdf(api, separate, "foreign.pdf", make_pdf([CURRENT_METHOD]))
    path = f"{PROJECTS}/{project}/runs"

    invalid = [
        ("paper_discussion", {}),
        ("paper_discussion", {"version_ids": [paper["id"]]}),
        ("paper_discussion", {"version_ids": [str(uuid4()) for _ in range(13)]}),
        ("field_survey", {}),
        ("field_survey", {"version_ids": []}),
        ("field_survey", {"version_ids": [str(uuid4()) for _ in range(65)]}),
        ("field_survey", {"version_ids": [paper["id"], paper["id"]]}),
    ]
    for skill, selection in invalid:
        response = api.post(path, json={"skill": skill, "question": QUESTION, **selection})
        assert response.status_code == 422, response.text

    for skill in ("paper_discussion", "field_survey"):
        response = api.post(path, json={
            "skill": skill, "question": QUESTION, "version_ids": [paper["id"], foreign["id"]],
        })
        assert response.status_code == 404, response.text
        assert CURRENT_METHOD not in response.text
    assert api.get(path).json() == []


def test_scoped_follow_up_keeps_original_report_and_unselected_collectors(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Scoped follow-up")
    left = import_pdf(api, project, "left.pdf", make_pdf([
        "We propose a sparse retrieval method. The GPU is NVIDIA A40. The batch size was 2.",
    ]))
    right = import_pdf(api, project, "right.pdf", make_pdf([
        "We propose a distinct dense retrieval method. The GPU is NVIDIA A100-80GB. The batch size was 8.",
    ]))
    run = enqueue(api, project, [left["id"], right["id"]], skill="vlm_token_pruning")
    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    offline_worker(settings)
    original = api.get(f"{path}/report").json()
    assert original["papers"][0]["fields"]["hardware"]["value"] == "NVIDIA A40"
    assert api.get(path).json()["report_revision"] == 1
    scope = {"version_ids": [left["id"]], "fields": ["batch_size"]}
    request = {"expected_revision": 1, "decision": "follow_up", "note": "Check just the batch size."}
    invalid = api.post(f"{path}/review", json={**request, "follow_up_scope": {"version_ids": [str(uuid4())]}})
    assert invalid.status_code == 422, invalid.text
    response = api.post(f"{path}/review", json={**request, "follow_up_scope": scope})
    assert response.status_code == 202, response.text
    queued = api.get(path).json()
    assert queued["status"] == "queued" and queued["report_revision"] == 1
    assert api.get(f"{path}/report").json() == original
    offline_worker(settings)

    report = api.get(f"{path}/report").json()
    assert (report["generation"], report["parent_revision"]) == (2, 1)
    assert report["follow_up"] == {"note": request["note"], "scope": scope}
    assert report["papers"][1] == original["papers"][1]
    assert report["papers"][0]["fields"]["hardware"] == original["papers"][0]["fields"]["hardware"]
    assert report["papers"][0]["fields"]["batch_size"]["value"] == "2"
    events = trace(api, path)
    follow_up_event, = [event for event in events if event["type"] == "review.follow_up"]
    tool_events = [event for event in events if event["seq"] > follow_up_event["seq"] and event["type"] == "tool.call"]
    assert {event["payload"]["version_id"] for event in tool_events} == {left["id"]}
    assert api.get(f"{path}/report", params={"revision": 1}).json() == original


def test_field_survey_reads_the_full_selection_and_tracks_missing_evidence(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Full literature corpus")
    matching = [
        import_pdf(api, project, f"method-{index}.pdf", make_pdf([
            f"We propose sparse graph retrieval method G{index} for scientific literature search.",
            f"We evaluate on the Citation Context benchmark and improve recall by {10 + index}%.",
        ]))
        for index in range(32)
    ]
    unrelated = import_pdf(api, project, "unrelated.pdf", make_pdf(["Baroque painters exhibited portraits in Venice."]))
    versions = [paper["id"] for paper in [*matching, unrelated]]
    run = enqueue(api, project, versions, skill="field_survey", question=QUESTION)
    offline_worker(settings)

    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    status = api.get(path).json()
    assert status["status"] == "awaiting_review", status
    assert status["usage"]["model_calls"] == 0
    assert status["request"]["budget"]["max_tool_calls"] == 6 * len(versions)
    assert 0 < status["usage"]["tool_calls"] <= status["request"]["budget"]["max_tool_calls"]
    response = api.get(f"{path}/report")
    assert response.status_code == 200, response.text
    report = response.json()
    assert [paper["version"]["id"] for paper in report["papers"]] == versions
    assert report["skill"] == "field_survey"
    assert report["comparisons"] == []
    research = report["research"]
    assert research["kind"] == "field_survey"
    assert research["coverage"] == {"total": len(versions), "with_evidence": len(matching)}
    assert research["synthesis_batches"] == {"total": 5, "with_synthesis": 0}
    assert research["gaps"]
    evidence = evidence_cells(report)
    assert {source["version_id"] for source in evidence.values()} == set(versions[:-1])
    citations = cited_ids(research)
    assert citations and citations <= evidence.keys()
    assert {stage["role"] for stage in research["stages"]} >= {"synthesizer", "finalizer"}
    events = trace(api, path)
    assert events[-1]["type"] == "report.ready"
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))


def test_field_survey_reads_general_methods_and_outcomes_without_hardware_queries(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Archive survey")
    method = "Our approach compares historical catalog entries through a provenance-based coding protocol."
    result = "Our results indicate that earlier entries report provenance more consistently."
    paper = import_pdf(api, project, "historical-archives.pdf", make_pdf(
        ["Historical catalog research."],
        [method],
        [result],
        ["The archive was relocated in the following calendar year."],
    ))
    run = enqueue(api, project, [paper["id"]], skill="field_survey",
                  question="How do historical catalogs describe provenance?")
    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    offline_worker(settings)

    report = api.get(f"{path}/report").json()
    fields = report["papers"][0]["fields"]
    assert fields["method"]["evidence"]["quote"] == method
    assert fields["result"]["evidence"]["quote"] == result
    searches = [
        json.loads(row["payload"]["arguments"])["query"]
        for row in trace(api, path)
        if row["type"] == "tool.call" and row["payload"]["name"] == "search_passages"
    ]
    assert len(searches) >= 2
    assert all("NVIDIA" not in query and "visual tokens" not in query for query in searches)


def test_paper_discussion_revision_preserves_brief_and_pdf_backlinks(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Research discussion")
    bibtex = "@article{graph, title={Graph Search}, doi={10.1234/graph}}"
    previous_pdf = make_pdf(["First page overview."], [OLD_METHOD])
    previous = import_pdf(api, project, "graph-v1.pdf", previous_pdf, bibtex)
    current = import_pdf(api, project, "graph-v2.pdf", make_pdf([CURRENT_METHOD]), bibtex)
    duplicate_paper = api.post(f"{PROJECTS}/{project}/runs", json={
        "skill": "paper_discussion", "question": QUESTION, "version_ids": [previous["id"], current["id"]],
    })
    assert duplicate_paper.status_code == 422, duplicate_paper.text
    comparison = import_pdf(api, project, "neighbors.pdf", make_pdf([
        "We introduce a sparse graph retrieval approach with simulated neighborhoods.",
        "Our results show that citation search improves by 18%.",
    ]))
    run = enqueue(api, project, [previous["id"], comparison["id"]], skill="paper_discussion", question=QUESTION)
    offline_worker(settings)

    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    response = api.get(f"{path}/report")
    assert response.status_code == 200, response.text
    draft = response.json()
    research = draft["research"]
    assert research["kind"] == "paper_discussion"
    assert research["coverage"] == {"total": 2, "with_evidence": 2}
    assert [paper["version"]["id"] for paper in draft["papers"]] == [previous["id"], comparison["id"]]
    evidence = evidence_cells(draft)
    citations = cited_ids(research)
    assert citations and citations <= evidence.keys()
    assert {evidence[key]["version_id"] for key in citations} == {previous["id"], comparison["id"]}
    for source in evidence.values():
        pdf_path, page = source["pdf_path"].split("#page=")
        assert page == str(source["page"])
        source_url = f"{PROJECTS}/{project}/versions/{source['version_id']}"
        assert pdf_path == f"{source_url}/pdf"
        text = api.get(f"{source_url}/pages/{page}").json()["text"]
        assert source["quote"] in " ".join(text.split())

    previous_method = draft["papers"][0]["fields"]["method"]
    assert previous_method["evidence"]["page"] == 2
    assert OLD_METHOD in previous_method["evidence"]["quote"]
    assert api.get(previous_method["evidence"]["pdf_path"].split("#", 1)[0]).content == previous_pdf
    correction = api.post(f"{path}/review", json={
        "expected_revision": 1,
        "edits": [{"version_id": current["id"], "field_id": "method"}],
    })
    assert correction.status_code == 422, correction.text

    response = api.post(f"{path}/review", json={"expected_revision": 1, "note": "Confirmed PDF sources"})
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "completed", "revision": 2}
    assert api.get(f"{path}/report", params={"revision": 1}).json() == draft
    confirmed = api.get(f"{path}/report").json()
    assert confirmed["parent_revision"] == 1
    assert confirmed["research"] == research
    assert evidence_cells(confirmed) == evidence

    markdown = api.get(f"{path}/export/md", params={"revision": 2})
    yaml_export = api.get(f"{path}/export/yaml", params={"revision": 2})
    assert markdown.status_code == yaml_export.status_code == 200
    assert yaml.safe_load(yaml_export.text) == confirmed
    for section in research["sections"]:
        assert section["title"] in markdown.text
    assert "Confirmed PDF sources" in markdown.text
    assert f"/versions/{previous['id']}/pdf#page=2" in markdown.text


def test_model_discussion_records_synthesis_and_independent_audit(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Audited literature discussion")
    first = import_pdf(api, project, "sparse.pdf", make_pdf([OLD_METHOD]))
    second = import_pdf(api, project, "neighbors.pdf", make_pdf([
        "We introduce a sparse graph retrieval approach with simulated neighborhoods.",
    ]))
    run = enqueue(api, project, [first["id"], second["id"]], skill="paper_discussion", question=QUESTION,
                  mode="model", model_profile="local", budget={"max_model_calls": 2})
    requests = []
    summaries = ["使用稀疏图检索对文献引用排序。", "采用带有模拟邻域的稀疏图检索。"]

    def model(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "fixture-model"
        payload = json.loads(body["messages"][-1]["content"])
        assert payload["question"] == QUESTION
        requests.append(payload)
        if len(requests) == 1:
            assert "method" in payload["sections"]["methods"]
            methods = [row for row in payload["evidence"] if "method" in row["fields"]]
            assert len(methods) == 2
            reply = {"items": [
                {"section": "methods", "evidence_ids": [source["id"]], "summary": summary, "label": None}
                for source, summary in zip(methods, summaries, strict=True)
            ]}
        else:
            assert len(requests) == 2
            assert [proposal["summary"] for proposal in payload["draft"]] == summaries
            reply = {"checks": []}
            for proposal in payload["draft"]:
                source, = proposal["evidence"]
                reply["checks"].append({"id": proposal["id"], "support": source["quote"], "verdict": "supported"})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(reply)}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 4},
        })

    with httpx.Client(transport=httpx.MockTransport(model)) as client:
        worker = Worker(settings, client=client)
        try:
            assert worker.once()
        finally:
            worker.close()

    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    status = api.get(path).json()
    assert status["status"] == "awaiting_review", status
    assert status["usage"]["model_calls"] == len(requests) == 2
    assert status["usage"]["input_tokens"] == 40 and status["usage"]["output_tokens"] == 8
    report = api.get(f"{path}/report").json()
    research = report["research"]
    stage_status = {stage["role"]: stage["status"] for stage in research["stages"]}
    assert stage_status["synthesizer"] == stage_status["evidence_auditor"] == "completed"
    assert stage_status["reviser"] == "skipped"
    persisted_stages = [event["payload"] for event in trace(api, path) if event["type"] == "research.stage"]
    assert [stage for stage in persisted_stages if stage["status"] != "running"] == research["stages"]
    methods = next(section for section in research["sections"] if section["kind"] == "methods")
    evidence = evidence_cells(report)
    for summary, paper in zip(summaries, [first, second], strict=True):
        item = next(item for item in methods["items"] if item["text"].endswith(summary))
        assert item["origin"] == "synthesis"
        evidence_id, = item["evidence_ids"]
        assert evidence[evidence_id]["version_id"] == paper["id"]

    correction = api.post(f"{path}/review", json={
        "expected_revision": 1, "edits": [{"version_id": first["id"], "field_id": "method"}],
    })
    assert correction.status_code == 200, correction.text
    confirmed = api.get(f"{path}/report").json()
    retained_research = json.dumps(confirmed["research"], ensure_ascii=False)
    assert summaries[0] not in retained_research
    assert summaries[1] in retained_research
    assert cited_ids(confirmed["research"]) <= evidence_cells(confirmed).keys()
    assert api.get(f"{path}/report", params={"revision": 1}).json() == report
