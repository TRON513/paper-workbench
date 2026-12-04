from __future__ import annotations

import json
from urllib.parse import urldefrag

import httpx
import pytest
from fastapi.testclient import TestClient

from paper_workbench.api import create_app
from paper_workbench.config import Settings
from test_workbench import PROJECTS, create_project, import_pdf, make_pdf

OLD_HARDWARE = "The inference experiment runs on an NVIDIA A100 GPU."
CURRENT_HARDWARE = "The inference experiment now runs on an NVIDIA H100 GPU."
FOREIGN_HARDWARE = "The inference experiment runs on an AMD MI300X GPU."


@pytest.fixture
def rag_api(tmp_path):
    settings = Settings(
        _env_file=None,
        WORKBENCH_DATA_DIR=tmp_path / "data",
        WORKBENCH_MODEL="fixture-model",
        WORKBENCH_MODEL_API_KEY="test-key",
        WORKBENCH_MODEL_BASE_URL="http://test-model.invalid/v1",
    )
    with TestClient(create_app(settings)) as api:
        yield api


def query(
    api: TestClient, project: str, question: str, *, mode: str = "evidence",
    version_ids: list[str] | None = None, top_k: int = 5, model_profile: str | None = None,
) -> httpx.Response:
    payload = {"question": question, "retrieval": "keyword", "mode": mode, "top_k": top_k}
    if version_ids is not None:
        payload["version_ids"] = version_ids
    if model_profile is not None:
        payload["model_profile"] = model_profile
    return api.post(f"{PROJECTS}/{project}/rag/answer", json=payload)


def test_keyword_rag_defaults_to_latest_and_can_read_a_frozen_revision(rag_api) -> None:
    project = create_project(rag_api, "VLM experiments")
    other = create_project(rag_api, "Foreign library")
    bibtex = "@article{pruning, title={Visual Token Pruning}, doi={10.1234/pruning}}"
    previous_pdf = make_pdf([OLD_HARDWARE])
    current_pdf = make_pdf(["This appendix begins with an overview."], [CURRENT_HARDWARE])
    previous = import_pdf(rag_api, project, "paper-v1.pdf", previous_pdf, bibtex)
    current = import_pdf(rag_api, project, "paper-v2.pdf", current_pdf, bibtex)
    foreign = import_pdf(rag_api, other, "other.pdf", make_pdf([FOREIGN_HARDWARE]))

    expected = [(None, current, 2, CURRENT_HARDWARE), ([previous["id"]], previous, 1, OLD_HARDWARE)]
    for selected, version, page, quote in expected:
        response = query(rag_api, project, "GPU hardware", version_ids=selected, top_k=1)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "evidence_only" and body["retrieval"] == "keyword"
        assert body["answer"] == [] and body["model"] is None
        source, = body["sources"]
        assert source["version_id"] == version["id"] and source["title"] == "Visual Token Pruning"
        assert source["page"] == page and quote in source["quote"]
        pdf_path, fragment = urldefrag(source["pdf_path"])
        assert fragment == f"page={page}"
        assert rag_api.get(pdf_path).content == (current_pdf if selected is None else previous_pdf)

    response = query(rag_api, project, "GPU hardware", version_ids=[current["id"], foreign["id"]])
    assert response.status_code == 404
    assert FOREIGN_HARDWARE not in response.text


def test_keyword_rag_reserves_a_hit_for_a_named_paper_acronym(rag_api) -> None:
    project = create_project(rag_api, "Named paper retrieval")
    named = import_pdf(
        rag_api, project, "named.pdf",
        make_pdf(
            ["This section discusses hardware criteria for future studies."],
            ["GPU hardware specifications:", CURRENT_HARDWARE],
        ),
        "@article{prune, title={PRUNE: Efficient Visual Tokens}}",
    )
    distractor = import_pdf(
        rag_api, project, "distractor.pdf",
        make_pdf(*[
            [f"GPU hardware benchmarking. GPU hardware specifications. GPU hardware profile {index}."]
            for index in range(4)
        ]),
        "@article{hardware, title={Accelerator Benchmarking}}",
    )

    response = query(rag_api, project, "GPU hardware", top_k=1)
    assert response.status_code == 200, response.text
    ordinary_hit, = response.json()["sources"]
    assert ordinary_hit["version_id"] == distractor["id"]

    response = query(rag_api, project, "PRUNE GPU hardware", top_k=1)
    assert response.status_code == 200, response.text
    named_hit, = response.json()["sources"]
    assert named_hit["version_id"] == named["id"]
    assert named_hit["page"] == 2 and CURRENT_HARDWARE in named_hit["quote"]


def test_rag_without_evidence_avoids_the_model(rag_api, monkeypatch) -> None:
    project = create_project(rag_api, "Retrieval")
    import_pdf(rag_api, project, "vision.pdf", make_pdf([CURRENT_HARDWARE]))
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("No evidence should not call the model"))) as client:
        monkeypatch.setattr(rag_api.app.state, "rag_client", client, raising=False)
        for question in ("zebrafish embryology", "What did they use?"):
            response = query(rag_api, project, question, mode="model")
            assert response.status_code == 200, response.text
            answer = response.json()
            assert answer["status"] == "insufficient_evidence"
            assert answer["answer"] == [] and answer["sources"] == []

    response = query(rag_api, project, "实验使用了什么硬件？")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "evidence_only"
    assert any("NVIDIA H100" in source["quote"] for source in result["sources"])


@pytest.mark.parametrize("wrong_source", [False, True])
def test_model_rag_only_returns_known_evidence_references(rag_api, monkeypatch, wrong_source: bool) -> None:
    project = create_project(rag_api, "VLM experiments")
    version = import_pdf(rag_api, project, "vision.pdf", make_pdf([CURRENT_HARDWARE]))
    question = "Which GPU hardware did the experiment use?"
    evidence_response = query(rag_api, project, question, top_k=1)
    assert evidence_response.status_code == 200, evidence_response.text
    expected_source, = evidence_response.json()["sources"]
    source_id = "unknown-source" if wrong_source else expected_source["id"]
    claim = {"text": "The experiment runs on an NVIDIA H100 GPU.", "source_ids": [source_id]}
    requests = []

    def model(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        assert payload["model"] == "fixture-model"
        messages = json.dumps(payload["messages"], ensure_ascii=False)
        assert question in messages and "NVIDIA H100" in messages and expected_source["id"] in messages
        requests.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps({"answer": [claim]})}}],
        })

    with httpx.Client(transport=httpx.MockTransport(model)) as client:
        monkeypatch.setattr(rag_api.app.state, "rag_client", client, raising=False)
        response = query(rag_api, project, question, mode="model", model_profile="local", top_k=1)
    assert response.status_code == 200, response.text
    assert len(requests) == 1
    result = response.json()
    assert result["sources"] == [expected_source]
    assert result["sources"][0]["version_id"] == version["id"]
    if wrong_source:
        assert result["status"] == "evidence_only"
        assert result["answer"] == [] and result["fallback_reason"]
    else:
        assert result["status"] == "answered" and result["model"] == "fixture-model"
        assert result["answer"] == [claim] and result["fallback_reason"] is None
