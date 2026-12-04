import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest

from paper_workbench.worker import Worker
from test_workbench import PROJECTS, create_project, import_pdf, make_pdf, workbench


def test_pause_drains_inflight_paper_before_another_worker_can_resume(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Pause an active research task")
    first = import_pdf(api, project, "first.pdf", make_pdf([
        "2 Method", "We propose a visual token selector based on attention scores.",
    ]))
    second = import_pdf(api, project, "second.pdf", make_pdf([
        "2 Method", "We propose a different visual token selector based on feature similarity.",
    ]))
    base = f"{PROJECTS}/{project}/deep-research"
    started = api.post(base, json={
        "question": "Compare the two visual token selectors.",
        "version_ids": [first["id"], second["id"]],
        "model_profile": "local",
        "max_model_calls": 8,
    })
    assert started.status_code == 202, started.text
    path = f"{base}/{started.json()['id']}"

    model_entered = Event()
    release_model = Event()
    chapter_entered = Event()
    release_chapter = Event()
    paper_calls = []
    report_calls = []
    report_text = {
        "methods": "两个方法都对视觉词元进行筛选，选择规则分别采用注意力和特征相似度。比较时可以固定同一层的剪枝位置。",
        "evidence": "现有证据交代了视觉词元如何筛选，尚缺两种选择规则在相同设置下的对比。比较前应记录各自的模型与计时范围。",
        "next": "在同一种视觉语言模型上固定输入与各层预算，运行注意力和相似度两组。在同一数据集上记录准确率和推理时延。",
        "overview": "两篇论文给出不同的视觉词元选择依据。将架构、保留预算和执行阶段对齐，有助于判断各选择规则的作用。",
    }

    def model(request):
        payload = json.loads(request.content)
        task = json.loads(payload["messages"][-1]["content"])
        if "kind" not in task:
            assert "title" not in task
            paper_calls.append(next(item["quote"] for item in task["evidence"].values() if item["field"] == "method"))
            if len(paper_calls) == 1:
                model_entered.set()
                assert release_model.wait(timeout=10), "The test did not release the first model call."
            method_id = next(key for key, item in task["evidence"].items() if item["field"] == "method")
            contribution_id = next(key for key, item in task["evidence"].items() if item["field"] == "contribution")
            content = {"fields": [
                {
                    "field": "method", "text": "该方法以给定信号筛选视觉词元。选择规则确定了后续需要参与模型计算的输入集合。",
                    "evidence_ids": [method_id],
                },
                {
                    "field": "overview", "text": "这项工作给出视觉词元筛选规则，用来决定哪些输入参与后续模型计算。",
                    "evidence_ids": [method_id],
                },
                {
                    "field": "contribution", "text": "作者提出按特征信号选择视觉词元的规则，为调整模型的视觉计算开销提供了一种实现方式。",
                    "evidence_ids": [contribution_id],
                },
            ]}
        else:
            kind = task["kind"]
            report_calls.append(kind)
            if kind == "methods":
                chapter_entered.set()
                assert release_chapter.wait(timeout=10), "The test did not release the first report chapter."
            evidence_ids = list({item["title"]: item["id"] for item in task["evidence"]}.values())
            content = {"paragraphs": [{"text": report_text[kind], "evidence_ids": evidence_ids}]}
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": json.dumps(content)}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5},
        })

    with httpx.Client(transport=httpx.MockTransport(model)) as client, ThreadPoolExecutor(max_workers=1) as pool:
        active = Worker(settings, client=client, parallelism=1)
        waiting = Worker(settings, client=client, parallelism=1)
        try:
            first_run = pool.submit(active.once)
            try:
                assert model_entered.wait(timeout=10), "The worker did not reach the first model request."
                pause = api.post(f"{path}/pause")
                assert pause.status_code == 200, pause.text
                assert pause.json()["status"] == "pausing"
                assert pause.json()["progress"]["completed"] == 0
                assert not waiting.once()
            finally:
                release_model.set()

            assert first_run.result(timeout=10)
            paused = api.get(path).json()
            assert paused["status"] == "paused"
            assert paused["progress"]["completed"] == 1
            assert paused["model_calls"] == 1
            assert len(paper_calls) == 1

            resume = api.post(f"{path}/resume")
            assert resume.status_code == 200, resume.text
            assert resume.json()["status"] == "queued"
            writing = pool.submit(waiting.once)
            try:
                assert chapter_entered.wait(timeout=10), "The worker did not reach the section model request."
                pause = api.post(f"{path}/pause")
                assert pause.status_code == 200, pause.text
                assert pause.json()["status"] == "pausing"
                assert not active.once()
            finally:
                release_chapter.set()
            assert writing.result(timeout=10)
            paused = api.get(path).json()
            assert paused["status"] == "paused"
            assert paused["model_calls"] == 3
            with waiting.library.db.connect() as connection:
                checkpoint = connection.execute(
                    "SELECT report_sections_json FROM deep_research_jobs WHERE run_id = ?", (started.json()["id"],),
                ).fetchone()[0]
            assert set(json.loads(checkpoint)) == {"methods"}

            again = api.post(f"{path}/resume")
            assert again.status_code == 200 and again.json()["status"] == "queued"
            assert active.once()

            final = api.get(path).json()
            assert final["status"] == "completed"
            assert final["progress"]["completed"] == 2
            assert final["model_calls"] == 6
            assert len(paper_calls) == len(set(paper_calls)) == 2
            assert report_calls == ["methods", "evidence", "next", "overview"]
        finally:
            active.close()
            waiting.close()


def test_card_search_indexes_bibliography_without_counting_empty_cards_as_covered(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Search paper cards by bibliography")
    valid = import_pdf(api, project, "reference.pdf", make_pdf([
        "2 Method", "We propose a robust visual token selector based on feature similarity.",
    ]), "@article{paper, title={Reference Paper}, author={Searchable Distinct}, doi={10.1234/cardid}}")
    empty = import_pdf(api, project, "cover-only.pdf", make_pdf(["Title"]))
    base = f"{PROJECTS}/{project}"
    started = api.post(f"{base}/deep-research", json={
        "question": "Compare existing visual token selectors.",
        "model_profile": "offline",
    })
    assert started.status_code == 202, started.text
    path = f"{base}/deep-research/{started.json()['id']}"

    def unexpected_model_request(_request):
        pytest.fail("The offline research task unexpectedly called a model.")

    with httpx.Client(transport=httpx.MockTransport(unexpected_model_request)) as client:
        worker = Worker(settings, client=client, parallelism=1)
        try:
            assert worker.once()
        finally:
            worker.close()

    detail = api.get(path).json()
    assert detail["status"] == "partial"
    assert detail["progress"]["total"] == 2
    assert detail["progress"]["completed"] == 1
    assert detail["progress"]["failed"] == 1
    papers = {item["version_id"]: item for item in api.get(f"{path}/papers").json()["items"]}
    assert papers[empty["id"]]["error"] == "no_usable_evidence"

    for query in ("Searchable Distinct", "10.1234/cardid"):
        response = api.get(f"{base}/paper-cards", params={"q": query})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["total"] == 1
        assert result["items"][0]["version_id"] == valid["id"]
