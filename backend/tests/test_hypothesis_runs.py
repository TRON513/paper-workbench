import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import httpx
from fastapi.testclient import TestClient

from paper_workbench import hypothesis_public
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.worker import Worker
from test_hypothesis_public import feed
from test_hypothesis_workflow import card
from test_workbench import PROJECTS, create_project, import_pdf, make_pdf


def test_hypothesis_route_resumes_and_scopes_confirmed_memory(tmp_path):
    settings = Settings(
        _env_file=None,
        WORKBENCH_DATA_DIR=tmp_path,
        WORKBENCH_API_MODEL_BASE_URL="https://model.invalid/v1",
        WORKBENCH_API_MODEL_SOL="gpt-6.2-sol",
        WORKBENCH_API_MODEL_ASTRA="gpt-6.2-astra",
    )
    requests = []
    proposals_started = Barrier(3, timeout=5)
    release_proposals = Event()

    def respond(request):
        body = json.loads(request.content)
        system, payload = body["messages"][0]["content"], json.loads(body["messages"][1]["content"])
        requests.append((body["model"], payload))
        if "scope" in payload:
            if not release_proposals.is_set():
                proposals_started.wait()
                assert release_proposals.wait(timeout=5)
            example = payload["scope"][0]
            assert len(payload["scope"]) == 1
            reply = {"cards": [card("空间证据", "成对证据有更高效用", example["evidence_ids"][0])]}
        elif "candidates" in payload:
            reply = {"checks": [{"id": "H1", "queries": ["visual token pruning"]}]}
        elif "逐条看原文" in system:
            reply = {"assessment": "测试反方引用。", "objections": []}
        elif "这条假设的作者" in system:
            reply = {"card": payload["card"], "revision": "保持匹配预算。"}
        elif "独立裁判" in system:
            reply = {
                "status": "ready_to_test", "summary": "需做匹配对照。",
                "evidence_ids": payload["card"]["evidence_ids"],
            }
        else:
            assert "简报撰写" in system
            citation = payload["cards"][0]["evidence"][0]["id"]
            reply = {"brief": f"在相同的逐层预算下对照两种选择规则 [{citation}]。"}
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(reply), "reasoning_content": "hidden-fixture",
            }}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
        })

    with TestClient(create_app(settings)) as api, httpx.Client(transport=httpx.MockTransport(respond)) as client:
        project = create_project(api, "Research")
        outside = create_project(api, "Outside")
        base = f"{PROJECTS}/{project}/hypothesis-runs"
        version = import_pdf(api, project, "selectors.pdf", make_pdf([
            "2 Method", "We introduce a visual token pruning method based on attention relevance and spatial coverage.",
            "Our experiments compare the method using LLaVA and POPE with 64 tokens.",
        ]))
        for state, text in [("confirmed", "固定逐层预算。"), ("proposed", "草稿记录。")]:
            memory = api.post(f"{PROJECTS}/{project}/memories", json={"text": text}).json()
            if state == "confirmed":
                confirmed = memory["id"]
                assert api.patch(f"{PROJECTS}/{project}/memories/{confirmed}", json={"state": state}).status_code == 200

        request = {"question": "在匹配预算下怎么找剪枝方法的缺口？"}
        assert api.post(base, json={**request, "model_profile": "local"}).status_code == 422
        assert api.post(base, json={**request, "model_profile": "api"}).status_code == 422
        headers = {"Idempotency-Key": "first"}
        started = api.post(base, json=request, headers=headers)
        assert started.status_code == 202, started.text
        record = started.json()
        assert record["model_profile"] == "api_sol"
        assert record["memory_count"] == 1
        run_id = record["id"]
        path = f"{base}/{run_id}"
        with api.app.state.library.db.connect() as connection:
            original = connection.execute("SELECT request_json FROM research_runs WHERE id = ?", (run_id,)).fetchone()
            legacy = json.loads(original[0])
            del legacy["public_topic"]
            connection.execute("UPDATE research_runs SET request_json = ? WHERE id = ?", (json.dumps(legacy), run_id))
        assert api.post(base, json=request, headers=headers).json()["id"] == run_id
        assert api.get(f"{PROJECTS}/{outside}/hypothesis-runs/{run_id}").status_code == 404
        assert api.get(f"{PROJECTS}/{project}/deep-research/{run_id}").status_code == 404

        def pause(phase):
            if phase == "critic:opening-search-plan":
                assert api.post(path + "/pause").json()["status"] == "pausing"

        worker = Worker(settings, client=client)
        try:
            with ThreadPoolExecutor(max_workers=1) as background:
                pending = background.submit(worker.once, pause)
                try:
                    proposals_started.wait()
                    live = api.get(path).json()
                    assert live["result"] is None
                    assert {item["phase"] for item in live["progress"]["timeline"] if item["status"] == "running"} == {
                        "proposal:theory", "proposal:empirical",
                    }
                finally:
                    release_proposals.set()
                assert pending.result(timeout=5)
            assert api.get(path).json()["status"] == "paused"
            assert not worker.once()
            assert len(requests) == 3
            assert api.post(path + "/resume").json()["status"] == "queued"
            assert worker.once()
            report = api.get(path).json()
            assert report["status"] == "completed", report
            assert sum("scope" in payload for _, payload in requests) == 2
            assert {name for name, _ in requests} == {"gpt-6.2-sol"}
            assert report["model_calls"] == len(requests)
            assert report["usage"] == {"tool_calls": 1, "input_tokens": 20 * len(requests),
                                       "output_tokens": 10 * len(requests)}
            result = report["result"]
            assert result["memory_ids"] == [confirmed]
            assert result["coverage"]["evidence_papers"] == 1
            assert result["cards"][0]["evidence"][0]["version_id"] == version["id"]
            timeline = report["progress"]["timeline"]
            assert all(item["status"] == "completed" for item in timeline)
            assert [item["phase"] for item in timeline].count("proposal:theory") == 1
            assert timeline[-1]["phase"] == "verify"
            assert "hidden-fixture" not in json.dumps(timeline)
            decision = next(item for item in timeline if item["phase"] == "H1:round-1:decision")
            assert "需做匹配对照" in json.dumps(decision, ensure_ascii=False)
            history = api.get(base).json()["runs"]
            assert "timeline" not in history[0]["progress"]
            with api.app.state.library.db.connect() as connection:
                connection.execute(
                    """DELETE FROM run_events WHERE run_id = ? AND type = 'hypothesis.phase_started'
                       AND json_extract(payload_json, '$.phase') = 'proposal:theory'""", (run_id,),
                )
                connection.execute(
                    """UPDATE run_events SET payload_json = ?
                       WHERE run_id = ? AND type = 'hypothesis.phase'
                         AND json_extract(payload_json, '$.phase') = 'proposal:theory'""",
                    (json.dumps({"phase": "proposal:theory"}), run_id),
                )
            old_proposal = next(item for item in api.get(path).json()["progress"]["timeline"]
                                if item["phase"] == "proposal:theory")
            assert old_proposal["status"] == "completed"
            assert "形成 1 个候选假设" in old_proposal["summary"]
            assert "started_at" not in old_proposal
            assert "finished_at" in old_proposal

            import_pdf(api, project, "recent.pdf", make_pdf(["A newly imported model compression paper."]))
            followup = {"parent_run_id": run_id, "parent_card_id": result["primary_card_id"],
                        "question": "如何进一步验证？", "model_profile": "api_astra"}
            assert api.post(f"{PROJECTS}/{outside}/hypothesis-runs", json=followup).status_code == 404
            next_run = api.post(base, json=followup).json()
            next_path = f"{base}/{next_run['id']}"
            assert next_run["progress"]["total"] == 1
            assert next_run["memory_count"] == 2
            first_astra = len(requests)
            assert worker.once()
            assert api.get(next_path).json()["status"] == "completed"
            assert {name for name, _ in requests[first_astra:]} == {"gpt-6.2-astra"}
            for _, payload in requests[first_astra:]:
                assert [item["kind"] for item in payload["project_memory"]] == ["project_convention", "prior_hypothesis"]
                assert payload["project_memory"][1]["status"] == "ready_to_test"
                assert payload["project_memory"][1]["stop_reason"] == "需做匹配对照。"
            assert api.delete(path).status_code == 204
            assert api.get(path).status_code == 404
            assert api.get(next_path).json()["status"] == "completed"
        finally:
            worker.close()


def test_public_search_replays_committed_requests_and_cites_the_original_page(tmp_path, monkeypatch):
    monkeypatch.setattr(hypothesis_public, "_SEARCH_INTERVAL", 0)
    monkeypatch.setattr(hypothesis_public, "_search_after", 0)
    settings = Settings(
        _env_file=None,
        WORKBENCH_DATA_DIR=tmp_path,
        WORKBENCH_API_MODEL_BASE_URL="https://model.invalid/v1",
        WORKBENCH_API_MODEL_SOL="gpt-6.2-sol",
    )
    question = "PRIVATE-FIXTURE-QUESTION: Which method covers this mechanism?"
    topic = "visual token pruning"
    arxiv_ids = {"submittedDate": "2610.13124v1", "relevance": "2410.11239v2"}
    queries = []

    def public_catalog(request):
        assert "Authorization" not in request.headers
        assert "PRIVATE-FIXTURE" not in str(request.url)
        if request.url.host == "export.arxiv.org":
            order = request.url.params["sortBy"]
            version = arxiv_ids[order]
            queries.append(request.url.params["search_query"])
            title = "A visual token pruning method" if order == "submittedDate" else "Graph sparsification"
            return httpx.Response(200, text=feed((
                f"https://arxiv.org/abs/{version}", title, "The abstract states a testable mechanism in public.",
            )))
        assert request.url.host == "arxiv.org"
        assert request.url.path in {f"/pdf/{identifier}" for identifier in arxiv_ids.values()}
        return httpx.Response(200, content=make_pdf(["Opening"], [
            "This comparative experiment uses graph sparsification and visual token pruning to retain joint evidence.",
        ]))

    def respond(request):
        body = json.loads(request.content)
        system, payload = body["messages"][0]["content"], json.loads(body["messages"][1]["content"])
        if "scope" in payload:
            example = payload["scope"][0]
            reply = {"cards": [card("空间证据", "成对证据有更高效用", example["evidence_ids"][0])]}
        elif "公开文献检索规划 Agent" in system:
            assert "private-fixture" not in json.dumps(payload).casefold()
            assert payload["public_topic"] == topic
            reply = {"cross_domain": ["graph sparsification"]}
        elif "candidates" in payload:
            reply = {"checks": [{"id": "H1", "queries": ["visual token pruning"]}]}
        elif "逐条看原文" in system:
            assert {item["evidence_level"] for item in payload["public_retrieved"]} == {"full_text"}
            reply = {"assessment": "公开论文覆盖核心机制。", "objections": []}
        elif "这条假设的作者" in system:
            reply = {"card": payload["card"], "revision": "扫描两条公开文献。"}
        elif "独立裁判" in system:
            public_source = next(item for item in payload["public_retrieved"] if item["lane"] == "recent")
            reply = {"status": "covered", "summary": "已有工作实现相同机制。", "evidence_ids": [public_source["id"]]}
        else:
            assert "简报撰写" in system
            public_source = next(item for item in payload["cards"][0]["evidence"] if item.get("source_kind") == "public")
            reply = {"brief": f"检索找到了覆盖该机制的公开论文 [{public_source['id']}]。"}
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(reply)}}],
        })

    with (
        TestClient(create_app(settings)) as api,
        httpx.Client(transport=httpx.MockTransport(respond)) as model,
        httpx.Client(transport=httpx.MockTransport(public_catalog)) as arxiv,
    ):
        project = create_project(api, "PRIVATE-FIXTURE-PROJECT")
        base = f"{PROJECTS}/{project}/hypothesis-runs"
        import_pdf(api, project, "local.pdf", make_pdf(["2 Method", "Visual token pruning uses attention relevance and spatial coverage."]))
        assert api.post(base, json={"question": question, "public_topic": topic + "\nother"}).status_code == 422
        launched = api.post(base, json={"question": question, "mode": "quick", "public_topic": topic})
        assert launched.status_code == 202, launched.text
        assert launched.json()["public_topic"] == topic
        path = f"{base}/{launched.json()['id']}"

        def pause(phase):
            if phase.startswith("public:recent:"):
                assert api.post(path + "/pause").json()["status"] == "pausing"

        worker = Worker(settings, client=model, public_client=arxiv)
        try:
            assert worker.once(after_checkpoint=pause)
            assert api.get(path).json()["status"] == "paused"
            assert len(queries) == 1
            assert api.post(path + "/resume").status_code == 200
            assert worker.once()
        finally:
            worker.close()
        record = api.get(path).json()
        assert record["status"] == "completed", record
        result = record["result"]
        assert result["cards"][0]["status"] == "covered"
        assert result["primary_card_id"] is None
        evidence = next(item for item in result["cards"][0]["evidence"] if item.get("source_kind") == "public")
        assert evidence["source_url"] == "https://arxiv.org/pdf/2610.13124v1#page=2"
        timeline = {item["phase"]: item for item in record["progress"]["timeline"]}
        public_phase = timeline["public:recent:1"]
        assert public_phase["sources"][0]["source_url"] == evidence["source_url"]
        assert topic in json.dumps(public_phase, ensure_ascii=False)
        assert {search["lane"] for search in result["public_research"]["searches"]} == {"recent", "cross_domain"}
        assert queries == ['all:"visual" AND all:"token" AND all:"pruning"', 'all:"graph" AND all:"sparsification"']
