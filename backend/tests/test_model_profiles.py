import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.config_support import ModelConfig
from paper_workbench.harness.model import CompatibleChat, ModelFailure
from paper_workbench.worker import Worker
from test_workbench import PROJECTS, create_project, import_pdf, make_pdf

QUOTE = "The hardware for all experiments was an NVIDIA H100 GPU."


def test_explicitly_truncated_provider_output_is_not_published_as_complete() -> None:
    def provider(_request):
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "length", "message": {"content": '{"items":[]}'},
        }]})

    config = ModelConfig("fixture", "http://model.invalid/v1", None, False)
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        model = CompatibleChat(config, client)
        for invocation in (model.complete_json, model.complete):
            with pytest.raises(ModelFailure, match="model_output_truncated"):
                invocation([{"role": "user", "content": "Summarize the evidence"}])


def test_sdk_preserves_keyless_gateway_options_and_schema_fallback(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-ambient-key")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "fixture-ambient-project")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "authorization: Bearer fixture-ambient-header\nX-Injected: fixture")
    formats = []

    def provider(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/proxy/v1/chat/completions"
        assert all(header not in request.headers for header in ("Authorization", "OpenAI-Project", "X-Injected"))
        assert request.headers["Content-Type"] == "application/json"
        assert request.extensions["timeout"]["read"] == 19
        payload = json.loads(request.content)
        assert payload["thinking"] == {"type": "disabled"}
        response_format = payload["response_format"]["type"]
        formats.append(response_format)
        if response_format == "json_schema":
            return httpx.Response(400, json={"error": {"message": "response_format json_schema is unsupported"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"items":[]}'}}]})

    config = ModelConfig("fixture-qwen", "http://local.invalid/proxy/v1", None, True)
    messages = [{"role": "user", "content": "Summarize the evidence"}]
    with httpx.Client(transport=httpx.MockTransport(provider), timeout=19) as client:
        model = CompatibleChat(config, client)
        for _ in range(2):
            assert model.complete_json_reply(messages, schema={"type": "object"}).message["content"] == '{"items":[]}'

    assert formats == ["json_schema", "json_object", "json_object"]


@pytest.mark.parametrize("api_model", ["gpt-6-luna", "gpt-6.1-terra"])
def test_profiles_route_rag_and_model_runs_to_gpt_by_default(tmp_path, monkeypatch, api_model) -> None:
    settings = Settings(
        _env_file=None, WORKBENCH_DATA_DIR=tmp_path,
        WORKBENCH_MODEL="fixture-qwen", WORKBENCH_MODEL_BASE_URL="http://local.invalid/v1",
        WORKBENCH_API_MODEL=api_model, WORKBENCH_API_MODEL_BASE_URL="https://api.openai.com/v1",
        WORKBENCH_API_MODEL_API_KEY="fixture-secret",
        WORKBENCH_API_MODEL_SOL="gpt-6.2-sol", WORKBENCH_API_MODEL_ASTRA="gpt-6.2-astra",
    )
    models = {"api": api_model, "api_sol": "gpt-6.2-sol", "api_astra": "gpt-6.2-astra"}
    requests = []

    def provider(request):
        body = json.loads(request.content)
        requests.append((request.url.host, body["model"]))
        if request.url.host == "api.openai.com":
            assert request.headers["Authorization"] == "Bearer fixture-secret"
            if body["model"] == api_model:
                assert body["reasoning_effort"] == "none"
            else:
                assert "reasoning_effort" not in body
            assert body["store"] is False
            assert "temperature" not in body
            assert body["max_completion_tokens"] > 0 and "max_tokens" not in body
        else:
            assert "Authorization" not in request.headers
            assert "max_tokens" in body and "max_completion_tokens" not in body
        result = {"answer": [{"text": QUOTE, "source_ids": ["S1"]}]} if "response_format" in body else None
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    with TestClient(create_app(settings)) as api, httpx.Client(transport=httpx.MockTransport(provider)) as client:
        monkeypatch.setattr(api.app.state, "rag_client", client)
        capabilities = api.get(f"{PROJECTS}/capabilities").json()
        assert capabilities["default_model_profile"] == "api" and capabilities["model"] == api_model
        assert capabilities["models"] == [
            {"id": "local", "label": "fixture-qwen", "kind": "local"},
            *({"id": profile, "label": name, "kind": "api"} for profile, name in models.items()),
        ]

        project = create_project(api, "Model profiles")
        paper = import_pdf(api, project, "fixture.pdf", make_pdf([QUOTE]))
        path = f"{PROJECTS}/{project}"
        question = {"question": "Which GPU hardware did the experiment use?"}
        for profile, name in {"local": "fixture-qwen", **models}.items():
            response = api.post(f"{path}/rag/answer", json={**question, "model_profile": profile})
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "answered"
            assert response.json()["model_profile"] == profile and response.json()["model"] == name
        assert api.post(f"{path}/rag/answer", json=question).json()["model_profile"] == "api"
        assert api.post(f"{path}/rag/answer", json={**question, "model_profile": "other"}).status_code == 422
        run_input = {**question, "version_ids": [paper["id"]], "skill": "paper_review", "mode": "model"}
        headers = {"Idempotency-Key": "pin-profile"}
        response = api.post(f"{path}/runs", json={**run_input, "model_profile": "api"}, headers=headers)
        assert response.status_code == 202, response.text
        run = response.json()
        assert run["request"]["model_profile"] == "api" and run["model_label"] == api_model
        assert api.post(f"{path}/runs", json=run_input, headers=headers).json()["id"] == run["id"]
        assert api.post(f"{path}/runs", json={**run_input, "model_profile": "local"}, headers=headers).status_code == 409
        assert api.post(f"{path}/runs", json={**run_input, "model_profile": "unknown"}).status_code == 422
        worker = Worker(settings, client=client, parallelism=1)
        try:
            assert worker.once()
            detail = api.get(f"{path}/runs/{run['id']}").json()
            assert detail["status"] == "awaiting_review", detail
            assert requests[:4] == [
                ("local.invalid", "fixture-qwen"), *(("api.openai.com", name) for name in models.values()),
            ]
            assert requests[4:] and set(requests[4:]) == {("api.openai.com", api_model)}

            deep_path = f"{path}/deep-research"
            for profile, name in models.items():
                deep = api.post(deep_path, json={**question, "model_profile": profile, "max_model_calls": 1})
                assert deep.status_code == 202, deep.text
                task = deep.json()
                assert task["model_profile"] == profile and task["model_label"] == name
                start = len(requests)
                assert worker.once()
                assert set(requests[start:]) == {("api.openai.com", name)}
                assert api.get(f"{deep_path}/{task['id']}").json()["status"] in {"completed", "partial"}

            redone = api.post(f"{deep_path}/{task['id']}/reanalyze", json={"model_profile": "api_sol"})
            assert redone.status_code == 202 and redone.json()["model_label"] == models["api_sol"]
        finally:
            worker.close()


def test_official_api_requires_key_and_missing_profile_uses_evidence(tmp_path, monkeypatch) -> None:
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path, WORKBENCH_API_MODEL="gpt-6-luna",
                        WORKBENCH_API_MODEL_BASE_URL="https://api.openai.com/v1", WORKBENCH_API_MODEL_API_KEY="")

    def unexpected(_request):
        raise AssertionError("Legacy requests must not contact an API-only provider")

    with TestClient(create_app(settings)) as api, httpx.Client(transport=httpx.MockTransport(unexpected)) as client:
        monkeypatch.setattr(api.app.state, "rag_client", client)
        assert api.get(f"{PROJECTS}/capabilities").json()["models"] == []
        project = create_project(api, "API only")
        paper = import_pdf(api, project, "fixture.pdf", make_pdf([QUOTE]))
        path = f"{PROJECTS}/{project}"
        question = {"question": "GPU hardware"}
        explicit = {**question, "model_profile": "api"}
        assert api.post(f"{path}/rag/answer", json=explicit).status_code == 503
        answer = api.post(f"{path}/rag/answer", json=question).json()
        assert answer["status"] == "evidence_only" and answer["model_profile"] is None
        run_input = {**question, "version_ids": [paper["id"]], "mode": "model"}
        assert api.post(f"{path}/runs", json=run_input).status_code == 503
        api.app.state.workbench_settings = Settings(
            _env_file=None, WORKBENCH_API_MODEL="gpt-6-luna", WORKBENCH_API_MODEL_BASE_URL="http://compatible.invalid/v1",
        )
        capabilities = api.get(f"{PROJECTS}/capabilities").json()
        assert capabilities["default_model_profile"] == "api" and capabilities["models"][0]["id"] == "api"
        assert api.post(f"{path}/runs", json=run_input).status_code == 202
        deep = api.post(f"{path}/deep-research", json=question)
        assert deep.status_code == 202 and deep.json()["model_profile"] == "api"


def test_legacy_model_run_can_replay_with_original_signature(tmp_path) -> None:
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path, WORKBENCH_MODEL="legacy",
                        WORKBENCH_MODEL_BASE_URL="http://local.invalid/v1", WORKBENCH_MODEL_API_KEY="")
    with TestClient(create_app(settings)) as api:
        project = create_project(api, "Legacy model jobs")
        paper = import_pdf(api, project, "fixture.pdf", make_pdf([QUOTE]))
        path = f"{PROJECTS}/{project}/runs"
        body = {"question": "GPU hardware", "version_ids": [paper["id"]], "mode": "model", "skill": "paper_review",
                "model_profile": "local"}
        headers = {"Idempotency-Key": "legacy-run"}
        initial = api.post(path, json=body, headers=headers).json()
        assert initial["request"]["model_profile"] == "local"
        with api.app.state.library.db.connect() as connection:
            signature, = connection.execute("SELECT model_signature FROM research_runs WHERE id = ?", (initial["id"],)).fetchone()
            assert signature == hashlib.sha256(b"legacy\nhttp://local.invalid/v1\nFalse").hexdigest()
            connection.execute("UPDATE research_runs SET request_json = json_remove(request_json, '$.model_profile') WHERE id = ?",
                               (initial["id"],))
        replay = api.post(path, json=body, headers=headers)
        assert replay.status_code == 202 and replay.json()["id"] == initial["id"]
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
            "choices": [{"message": {"content": ""}}],
        }))) as client:
            worker = Worker(settings, client=client, parallelism=1)
            try:
                assert worker.once()
            finally:
                worker.close()
        assert api.get(f"{path}/{initial['id']}").json()["status"] == "awaiting_review"
