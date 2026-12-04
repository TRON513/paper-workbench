from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
import paper_workbench.run_store as run_store_module
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.harness.context import Context
from paper_workbench.harness.offline import observations_in
from paper_workbench.harness.tools import page_windows
from paper_workbench.run_store import LeaseLost, RunStore
from paper_workbench.worker import Worker

PROJECTS = "/api/v1/projects"
FINAL_BUDGET = "Final visual tokens: 64."
LARGE_BUDGET = "An alternate setup uses 640 visual tokens."
AVERAGE_BUDGET = "Cross-layer average visual tokens: 64."
BENCHMARK = "We evaluate on POPE with the same image inputs."


@pytest.fixture
def workbench(tmp_path):
    settings = Settings(
        _env_file=None,
        WORKBENCH_DATA_DIR=tmp_path / "workbench",
        WORKBENCH_MODEL="fixture-model",
        WORKBENCH_MODEL_BASE_URL="http://test-model.invalid/v1",
    )
    with TestClient(create_app(settings)) as api:
        yield api, settings


@contextmanager
def legacy_worker_queue(database):
    # The current worker joins this subtype even when building a historical fixture.
    with database.connect() as connection:
        connection.execute("CREATE TABLE hypothesis_jobs (run_id TEXT PRIMARY KEY, control TEXT)")
    try:
        yield
    finally:
        with database.connect() as connection:
            connection.execute("DROP TABLE hypothesis_jobs")


def make_pdf(*pages: list[str]) -> bytes:
    """Write a minimal, text-based PDF with one line per string."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{' '.join(f'{4 + index * 2} 0 R' for index in range(len(pages)))}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for lines in pages:
        content_id = len(objects) + 2
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        stream = "BT /F1 11 Tf 15 TL 48 740 Td\n"
        for line in lines:
            literal = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream += f"({literal}) Tj T*\n"
        contents = (stream + "ET\n").encode("ascii")
        objects.append(f"<< /Length {len(contents)} >>\nstream\n".encode() + contents + b"endstream")
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, data in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + data + b"\nendobj\n")
    start = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(output)


def create_project(api: TestClient, name: str) -> str:
    response = api.post(PROJECTS, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def import_pdf(api: TestClient, project: str, filename: str, data: bytes, bibtex: str | None = None) -> dict:
    files = {"pdf": (filename, data, "application/pdf")}
    if bibtex is not None:
        files["bibtex"] = ("library.bib", bibtex, "text/plain")
    response = api.post(f"{PROJECTS}/{project}/imports", files=files)
    assert response.status_code == 201, response.text
    return response.json()["version"]


def enqueue(api: TestClient, project: str, versions: list[str], *, key: str | None = None, **options) -> dict:
    headers = {"Idempotency-Key": key} if key is not None else {}
    request = {"question": "Compare visual token budgets", "version_ids": versions, "skill": "vlm_token_pruning", **options}
    response = api.post(f"{PROJECTS}/{project}/runs", json=request, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()


def trace(api: TestClient, run_path: str, after: int | None = None) -> list[dict]:
    headers = {"Last-Event-ID": str(after)} if after is not None else {}
    response = api.get(f"{run_path}/events", headers=headers)
    assert response.status_code == 200 and "event: done" in response.text
    return [
        json.loads(frame.split("data: ", 1)[1])
        for frame in response.text.split("\n\n")
        if "event: trace" in frame
    ]


def tool_reply(call_id: str, name: str, arguments: dict) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "tool_calls": [{
            "id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)},
        }]}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
    })


def test_library_preserves_pdf_revision_and_project_scope(workbench) -> None:
    api, _settings = workbench
    project = create_project(api, "VLM")
    outside_project = create_project(api, "Other")
    bibtex = "@article{scope, title={Experimental token budget}, doi={10.1234/fixture}}"
    original = make_pdf(["An abstract without the result."], [FINAL_BUDGET])
    first = import_pdf(api, project, "first.pdf", original, bibtex)
    repeat = api.post(f"{PROJECTS}/{project}/imports", files={"pdf": ("renamed.pdf", original, "application/pdf")})
    assert repeat.status_code == 200
    assert repeat.json() == {"created": False, "version": first}

    current = import_pdf(api, project, "updated.pdf", make_pdf([AVERAGE_BUDGET]), bibtex)
    assert first["paper_id"] == current["paper_id"]
    assert first["id"] != current["id"]
    assert first["sha256"] != current["sha256"]
    assert first["title"] == "Experimental token budget"
    assert first["page_count"] == 2
    assert [version["id"] for version in api.get(f"{PROJECTS}/{project}/papers").json()] == [current["id"], first["id"]]

    old_path = f"{PROJECTS}/{project}/versions/{first['id']}"
    passages = api.get(f"{old_path}/passages", params={"query": "final tokens"}).json()
    assert [entry["page_index"] for entry in passages] == [2]
    assert api.get(f"{old_path}/pages/2").json()["text"] == FINAL_BUDGET
    assert api.get(f"{old_path}/pages/3").status_code == 404
    pdf = api.get(f"{old_path}/pdf")
    assert pdf.content == original
    assert pdf.headers["content-disposition"].startswith("inline")
    for suffix in ("pdf", "pages/2", "passages?query=tokens"):
        assert api.get(f"{PROJECTS}/{outside_project}/versions/{first['id']}/{suffix}").status_code == 404
    rejected_run = api.post(f"{PROJECTS}/{outside_project}/runs", json={
        "question": "Find tokens", "version_ids": [first["id"]],
    })
    assert rejected_run.status_code == 404


def test_offline_run_replay_revision_and_export(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "VLM")
    outside_project = create_project(api, "Other")
    first = import_pdf(api, project, "final-layer.pdf", make_pdf([FINAL_BUDGET, "NVIDIA A100"]))
    second = import_pdf(api, project, "average-layer.pdf", make_pdf([AVERAGE_BUDGET, "NVIDIA A40"]))
    organization = api.patch(f"{PROJECTS}/{project}/papers/{first['paper_id']}", json={"tags": ["personal"], "reading_status": "read"})
    assert organization.status_code == 200
    versions = [first["id"], second["id"]]
    run = enqueue(api, project, versions, key="test-comparison")
    assert enqueue(api, project, versions, key="test-comparison")["id"] == run["id"]
    assert api.post(f"{PROJECTS}/{project}/runs", json={
        "question": "Different question", "version_ids": versions,
    }, headers={"Idempotency-Key": "test-comparison"}).status_code == 409
    assert api.get(f"{PROJECTS}/{outside_project}/runs/{run['id']}").status_code == 404

    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Offline mode called a model"))) as client:
        worker = Worker(settings, client=client)
        assert worker.once()
        assert not worker.once()
    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    status = api.get(path).json()
    assert status["status"] == "awaiting_review"
    assert all(step["status"] == "completed" for step in status["steps"])
    assert status["usage"]["model_calls"] == 0
    assert status["usage"]["tool_calls"] > 0
    events = trace(api, path)
    assert events[-1]["type"] == "report.ready"
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    assert trace(api, path, after=events[-3]["seq"]) == events[-2:]

    draft = api.get(f"{path}/report").json()
    comparison = next(item for item in draft["comparisons"] if item["metric"] == "budget")
    assert comparison["alignment"] == "different_conditions"
    assert "mismatch:budget_kind" in comparison["blockers"]
    assert len(comparison["evidence_ids"]) == 2
    assert [paper["fields"]["budget"]["value"] for paper in draft["papers"]] == ["64", "64"]
    assert api.get(f"{path}/export/yaml", params={"revision": 1}).status_code == 409
    assert api.get(f"{path}/export/yaml", params={"revision": 1, "draft": True}).status_code == 409
    assert api.get(f"{path}/export/md", params={"revision": 1}).status_code == 409
    draft_export = api.get(f"{path}/export/md", params={"revision": 1, "draft": True})
    assert draft_export.status_code == 200
    assert "-draft.md" in draft_export.headers["content-disposition"]
    assert "> 草稿 · 待人工复核" in draft_export.text
    assert f"http://testserver{PROJECTS}/{project}/versions/" in draft_export.text

    edit = {"version_id": first["id"], "field_id": "hardware", "observation": {
        "field_id": "hardware", "page": 1, "value": "NVIDIA A40", "quote": "NVIDIA A40 was used for the trial.",
    }}
    bad_review = api.post(f"{path}/review", json={"expected_revision": 1, "edits": [edit]})
    assert bad_review.status_code == 422
    valid_review = api.post(f"{path}/review", json={
        "expected_revision": 1, "note": "Confirmed different aggregation schemes.",
        "edits": [{"version_id": first["id"], "field_id": "hardware"}],
    })
    assert valid_review.status_code == 200, valid_review.text
    assert valid_review.json() == {"status": "completed", "revision": 2}
    assert api.post(f"{path}/review", json={"expected_revision": 1}).status_code == 409
    assert api.get(f"{path}/report", params={"revision": 1}).json() == draft
    confirmed = api.get(f"{path}/report").json()
    assert confirmed["parent_revision"] == 1
    assert confirmed["papers"][0]["fields"]["hardware"]["reason"] == "removed_by_review"
    assert confirmed["papers"][0]["fields"]["budget"]["status"] == "confirmed"
    md = api.get(f"{path}/export/md", params={"revision": 2})
    yaml_response = api.get(f"{path}/export/yaml", params={"revision": 2})
    assert md.status_code == yaml_response.status_code == 200
    assert "#page=1" in md.text and "different aggregation schemes" in md.text
    assert "待人工复核" not in md.text
    assert yaml.safe_load(yaml_response.text) == confirmed
    assert "tags" not in confirmed["papers"][0]["version"] and "reading_status" not in confirmed["papers"][0]["version"]
    revisions = api.get(f"{path}/revisions").json()
    assert [(item["revision"], item["review_state"]) for item in revisions] == [(2, "confirmed"), (1, "draft")]
    assert api.get(f"{path}/feedback", params={"revision": 1}).status_code == 409
    feedback = api.get(f"{path}/feedback", params={"revision": 2}).json()
    assert feedback["parent_revision"] == 1
    assert feedback["versions"][0]["sha256"] == first["sha256"]
    change, = feedback["changes"]
    assert change["version_id"] == first["id"]
    assert (change["field_id"], change["operation"]) == ("hardware", "removed")


def test_general_paper_review_cites_evidence_and_limits_edits_to_workflow(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Literature management")
    method = "We propose a sparse graph retrieval method."
    first = import_pdf(api, project, "graph.pdf", make_pdf([
        "We investigate graph search for scientific literature.",
        method,
        "We evaluate on the Citation Context benchmark.",
        "Our results show that recall improves by 12%.",
        "A key limitation is the need for curated labels.",
    ]))
    second = import_pdf(api, project, "sparse.pdf", make_pdf([
        "We propose a weighted lexical ranking method.",
        "Our results show that coverage improved by 8%.",
    ]))
    run = enqueue(api, project, [first["id"], second["id"]], skill="paper_review", question="Summarize each paper")
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Offline mode called a model"))) as client:
        assert Worker(settings, client=client).once()

    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    report = api.get(f"{path}/report").json()
    fields = report["papers"][0]["fields"]
    assert set(fields) == {"research_question", "method", "dataset", "result", "limitations", "resources"}
    assert fields["method"]["status"] == "located"
    assert fields["method"]["value"] == fields["method"]["evidence"]["quote"] == method
    assert fields["method"]["evidence"]["version_id"] == first["id"]
    assert fields["resources"]["status"] == "missing" and fields["resources"]["reason"]
    assert report["comparisons"] == []

    response = api.post(f"{path}/review", json={
        "expected_revision": 1, "edits": [{"version_id": first["id"], "field_id": "budget"}],
    })
    assert response.status_code == 422
    assert api.get(f"{path}/report").json() == report


def test_live_adapter_rejects_unread_foreign_and_unquoted_values(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "VLM")
    version = import_pdf(api, project, "Frozen.pdf", make_pdf([FINAL_BUDGET, BENCHMARK, LARGE_BUDGET]))
    other = import_pdf(api, project, "Other.pdf", make_pdf([AVERAGE_BUDGET]))
    run = enqueue(api, project, [version["id"]], mode="model", model_profile="local", budget={
        "max_tool_calls": 4, "max_model_calls": 8, "max_followups_per_paper": 0,
    })
    observation = {
        "field_id": "budget", "value": "64", "page": 1, "quote": FINAL_BUDGET, "budget_kind": "final_count",
    }
    replies = iter([
        ("search", "search_passages", {"query": "final tokens"}),
        ("unread", "submit_findings", {"observations": [observation]}),
        ("scope", "read_pdf_page", {"page": 1, "version_id": other["id"]}),
        ("read", "read_pdf_page", {"page": 1}),
        ("submit", "submit_findings", {"observations": [
            observation,
            {"field_id": "hardware", "value": "A100", "page": 1, "quote": FINAL_BUDGET},
            {"field_id": "latency", "value": "64", "page": 1, "quote": AVERAGE_BUDGET},
            {"field_id": "initial_tokens", "value": "64", "page": 1, "quote": LARGE_BUDGET},
        ]}),
        ("finish", "submit_findings", {"observations": []}),
    ])
    requests = []

    def model(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        request_body = json.loads(request.content)
        assert request_body["model"] == "fixture-model"
        requests.append(request_body["messages"])
        call_id, name, arguments = next(replies)
        if call_id == "finish":
            reads = [json.loads(message["content"]) for message in request_body["messages"] if message.get("tool_call_id") == "read"]
            excerpt = next(item for item in reads[0]["excerpts"] if item["quote"] == FINAL_BUDGET)
            arguments["observations"] = [{"field_id": "budget", "value": "64", "budget_kind": "final_count",
                                          "excerpt_id": excerpt["excerpt_id"]}]
        return tool_reply(call_id, name, arguments)

    with httpx.Client(transport=httpx.MockTransport(model)) as client:
        assert Worker(settings, client=client).once()

    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    report = api.get(f"{path}/report").json()
    fields = report["papers"][0]["fields"]
    assert fields["budget"]["evidence"]["quote"] == FINAL_BUDGET
    assert fields["budget"]["evidence"]["version_id"] == version["id"]
    assert fields["hardware"]["status"] == fields["latency"]["status"] == "missing"
    assert fields["initial_tokens"]["status"] == "missing"
    events = trace(api, path)
    assert [event["payload"]["field"] for event in events if event["type"] == "evidence.rejected"] == [
        "budget", "hardware", "latency", "initial_tokens",
    ]
    assert next(event for event in events if event["type"] == "tool.error")["payload"]["call_id"] == "scope"
    assert len(requests) == 6
    assert report["usage"] == {"model_calls": 6, "tool_calls": 3, "input_tokens": 60, "output_tokens": 18}
    delivered = [message["content"] for messages in requests for message in messages if message["role"] == "tool"]
    assert any(FINAL_BUDGET in result for result in delivered)
    assert all(AVERAGE_BUDGET not in result for result in delivered)


def test_confirmed_memory_is_scoped_snapshotted_and_revocable(workbench) -> None:
    api, settings = workbench
    first = create_project(api, "VLM")
    other = create_project(api, "Other")
    pdf = make_pdf([FINAL_BUDGET])
    first_version = import_pdf(api, first, "paper.pdf", pdf)
    other_version = import_pdf(api, other, "paper.pdf", pdf)
    candidate = api.post(f"{PROJECTS}/{first}/memories", json={"text": "Prefill latency uses TTFT."})
    assert candidate.status_code == 201 and candidate.json()["state"] == "candidate"
    memory_id = candidate.json()["id"]
    memory_path = f"{PROJECTS}/{first}/memories/{memory_id}"
    options = {"mode": "model", "model_profile": "local", "budget": {"max_followups_per_paper": 0}}
    before_approval = enqueue(api, first, [first_version["id"]], **options)
    assert api.patch(memory_path, json={"state": "confirmed"}).json()["state"] == "confirmed"
    after_approval = enqueue(api, first, [first_version["id"]], **options)
    elsewhere = enqueue(api, other, [other_version["id"]], **options)
    assert api.get(f"{PROJECTS}/{other}/memories").json() == []
    assert api.patch(f"{PROJECTS}/{other}/memories/{memory_id}", json={"state": "revoked"}).status_code == 404
    assert api.patch(memory_path, json={"state": "revoked"}).json()["state"] == "revoked"
    assert api.patch(memory_path, json={"state": "confirmed"}).status_code == 409
    after_revocation = enqueue(api, first, [first_version["id"]], **options)

    received = []

    def model(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        received.append(json.loads(messages[1]["content"])["project_definitions"])
        return tool_reply("empty", "submit_findings", {"observations": []})

    with httpx.Client(transport=httpx.MockTransport(model)) as client:
        worker = Worker(settings, client=client)
        for run in (before_approval, after_approval, elsewhere, after_revocation):
            assert worker.once()
            run_path = f"{PROJECTS}/{run['project_id']}/runs/{run['id']}"
            report = api.get(f"{run_path}/report").json()
            assert report["memory_ids"] == ([memory_id] if run == after_approval else [])
    assert received == [[], [{"id": memory_id, "text": "Prefill latency uses TTFT."}], [], []]


def test_requested_follow_up_preserves_inputs_and_is_bounded_after_rate_limit(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "VLM")
    original = import_pdf(api, project, "first.pdf", make_pdf([FINAL_BUDGET, BENCHMARK]))
    run = enqueue(api, project, [original["id"]], mode="model", model_profile="local", budget={
        "max_model_calls": 2, "max_tool_calls": 1, "max_followups_per_paper": 0,
    })
    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    note = "Check how the visual token budget was measured."
    requests = []

    def model(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        requests.append(json.loads(messages[1]["content"]))
        if len(requests) == 2:
            return httpx.Response(429)
        return tool_reply("finish", "submit_findings", {"observations": []})

    with httpx.Client(transport=httpx.MockTransport(model)) as client:
        worker = Worker(settings, client=client)
        assert worker.once()
        draft = api.get(f"{path}/report").json()
        import_pdf(api, project, "second.pdf", make_pdf([AVERAGE_BUDGET]))
        follow_up = api.post(f"{path}/review", json={
            "expected_revision": 1, "decision": "follow_up", "note": note,
        })
        assert follow_up.status_code == 202
        assert api.get(path).json()["status"] == "queued"
        assert worker.once()

    new_draft = api.get(f"{path}/report").json()
    assert (new_draft["revision"], new_draft["generation"]) == (2, 2)
    assert [paper["version"]["id"] for paper in new_draft["papers"]] == [original["id"]]
    assert api.get(f"{path}/report", params={"revision": 1}).json() == draft
    assert new_draft["usage"]["model_calls"] == 2
    assert len(requests) == 3 and requests[1] == requests[2]
    assert note not in requests[0]["question"] and note in requests[1]["question"]
    retries = [event for event in trace(api, path) if event["type"] == "model.retry"]
    retry, = retries
    assert retry["payload"]["reason"] == "model_http_429"


def test_lease_takeover_preserves_checkpoint_and_fences_cancelled_workers(workbench, monkeypatch) -> None:
    api, settings = workbench
    project = create_project(api, "VLM")
    first = import_pdf(api, project, "first.pdf", make_pdf([FINAL_BUDGET]))
    second = import_pdf(api, project, "second.pdf", make_pdf([AVERAGE_BUDGET]))
    run = enqueue(api, project, [first["id"], second["id"]])
    step_one, step_two = (step["step_id"] for step in run["steps"] if step["kind"] == "collect")
    now = [100.0]
    monkeypatch.setattr(run_store_module, "time", SimpleNamespace(time=lambda: now[0]))
    with httpx.Client() as client:
        crashed = Worker(settings, client=client)
        lease, _ = crashed.runs.claim("first-worker", seconds=5)
        crashed.runs.start_step(lease, step_one)
        checkpoint = {"version": first, "fields": {"budget": {"value": "64"}}}
        crashed.runs.checkpoint(lease, step_one, checkpoint)
        crashed.runs.start_step(lease, step_two)
        resumed = RunStore(crashed.library.db)
        assert resumed.claim("second-worker", seconds=5) is None
        now[0] += 6
        new_lease, recovered_run = resumed.claim("second-worker", seconds=5)
        assert new_lease.epoch == lease.epoch + 1
        restored = {step["step_id"]: step for step in recovered_run["steps"]}
        assert restored[step_one]["status"] == "completed"
        assert json.loads(restored[step_one]["checkpoint_json"]) == checkpoint
        assert restored[step_two]["status"] == "pending"
        with pytest.raises(LeaseLost):
            crashed.runs.checkpoint(lease, step_two, checkpoint)
        resumed.start_step(new_lease, step_two)
        path = f"{PROJECTS}/{project}/runs/{run['id']}"
        assert api.post(f"{path}/cancel").json()["status"] == "cancelled"
        assert api.post(f"{path}/cancel").json()["status"] == "cancelled"
        assert resumed.claim("third-worker", seconds=5) is None
        with pytest.raises(LeaseLost):
            resumed.heartbeat(new_lease, seconds=5)
    events = trace(api, path)
    assert any(event["type"] == "run.resumed" for event in events)
    assert [event["type"] for event in events].count("run.cancelled") == 1
    assert api.get(path).json()["steps"][1]["attempts"] == 2


def test_context_compaction_keeps_retrievable_page_references() -> None:
    context = Context([{"role": "system", "content": "Preserve these research instructions."}], char_limit=1600)
    for page in range(1, 4):
        call_id = f"read-{page}"
        context.groups.append([
            {"role": "assistant", "tool_calls": [{"id": call_id}]},
            {"role": "tool", "tool_call_id": call_id, "content": json.dumps({"page": page, "text_windows": ["word " * 180]})},
        ])
    messages, stats = context.prepare()
    assert stats is not None and stats["groups_archived"] == 2
    assert stats["after_chars"] <= context.char_limit < stats["before_chars"]
    assert messages[0] == context.base[0]
    assert all(call_id in messages[1]["content"] for call_id in ("read-1", "read-2"))
    assert messages[-2]["tool_calls"][0]["id"] == messages[-1]["tool_call_id"] == "read-3"
    windows = page_windows(("Introduction only. " * 800) + "\n" + FINAL_BUDGET, "final visual tokens")
    assert any(FINAL_BUDGET in window for window in windows)
    assert sum(map(len, windows)) <= 4050


def test_rule_evidence_preserves_the_sentence_after_the_matched_value() -> None:
    sentence = (
        "We profiled the models on an NVIDIA A100-80GB with the same image resolution, "
        "input prompt length and output sequence for every baseline."
    )
    text = f"The following section describes our measurements. {sentence} The batch size was fixed."
    hardware = next(row for row in observations_in(text, 4) if row.field_id == "hardware")
    assert hardware.value == "NVIDIA A100-80GB"
    assert hardware.quote == sentence


class FixtureEmbedder:
    index_id = "fixture-embedder"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if "trigger outage" in texts:
            raise RuntimeError("simulated provider failure")
        return [[1.0, 0.0] if "tokens" in text.lower() else [0.0, 1.0] for text in texts]


def test_qdrant_hybrid_restricts_scope_and_falls_back_to_fts(workbench) -> None:
    qdrant = pytest.importorskip("qdrant_client")
    from paper_workbench.retrieval import HybridSearch, rrf

    api, settings = workbench
    project = create_project(api, "VLM")
    outside = create_project(api, "Other")
    original = import_pdf(api, project, "original.pdf", make_pdf([FINAL_BUDGET], [BENCHMARK]))
    revision = import_pdf(api, project, "revision.pdf", make_pdf([AVERAGE_BUDGET]))
    foreign = import_pdf(api, outside, "other.pdf", make_pdf(["Secret visual tokens: 64."]))
    library = api.app.state.library
    hybrid = HybridSearch(settings, library, client=qdrant.QdrantClient(":memory:"), embedder=FixtureEmbedder())
    try:
        for project_id, version in ((project, revision), (outside, foreign), (project, original)):
            hits, method = hybrid.search(project_id, version["id"], "visual tokens", 5)
            assert method == "hybrid"
            assert hits[0]["page_index"] == 1
            assert all(hit["version_id"] == version["id"] for hit in hits)
        fallback, method = hybrid.search(project, original["id"], "trigger outage", 5)
        assert method == "keyword_fallback:RuntimeError"
        assert fallback == library.search_passages(project, original["id"], "trigger outage", 5)
    finally:
        hybrid.close()
    fused = rrf([{"page_index": 3}, {"page_index": 5}], [{"page_index": 7}, {"page_index": 5}], 3)
    assert [hit["page_index"] for hit in fused] == [5, 3, 7]


def test_qdrant_search_keeps_legacy_papers_and_excludes_stale_pdf_text(workbench) -> None:
    qdrant = pytest.importorskip("qdrant_client")
    from paper_workbench.repair_pdf_text import repair_pdf_text
    from paper_workbench.retrieval import HybridSearch

    api, settings = workbench
    project = create_project(api, "VLM")
    repaired = import_pdf(api, project, "repair.pdf", make_pdf(["Repaired visual tokens."]))["id"]
    unchanged = import_pdf(api, project, "legacy.pdf", make_pdf(["Legacy visual tokens."]))["id"]
    versions = [repaired, unchanged]
    library = api.app.state.library
    with library.db.connect() as connection:
        connection.execute(
            "UPDATE pdf_pages SET text = ? WHERE version_id = ?", ("Corrupted visual tokens.", repaired),
        )

    def make_search():
        client = qdrant.QdrantClient(path=str(settings.workbench_data_dir / "test-qdrant"))
        return HybridSearch(settings, library, client=client, embedder=FixtureEmbedder())

    def snippets(search):
        return {hit["version_id"]: hit["snippet"]
                for hit in search.semantic_passages(project, versions, "visual tokens", 5)}

    search = make_search()
    expected = {repaired: "Repaired visual tokens.", unchanged: "Legacy visual tokens."}
    try:
        assert snippets(search) == {**expected, repaired: "Corrupted visual tokens."}
        points, _ = search.client.scroll(search.collection)
        search.client.delete_payload(search.collection, ["text_revision"], [point.id for point in points])

        repair_pdf_text(settings.workbench_data_dir, project, [repaired], apply=True)
        assert snippets(search) == expected
        assert search.client.count(search.collection, exact=True).count == 3
    finally:
        search.close()

    reopened = make_search()
    try:
        assert snippets(reopened) == expected
        assert reopened.client.count(reopened.collection, exact=True).count == 3
    finally:
        reopened.close()
