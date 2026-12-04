from __future__ import annotations

import re
from dataclasses import dataclass

import httpx
from openai import APIConnectionError, APIStatusError, OpenAI, omit

from ..config_support import ModelConfig
from ..contracts import Findings
from .tools import TOOL_CONTRACTS

SUBMIT = "submit_findings"
NO_REASONING_MODELS = ("gpt-6-luna", "gpt-6.1-terra", "gpt-5.6-luna")
DEFAULT_REASONING_MODELS = ("gpt-6.2-sol", "gpt-6.2-astra")
TOOL_SPECS = [
    {"type": "function", "function": {"name": name, "description": description, "parameters": contract.model_json_schema()}}
    for name, (contract, description) in {
        **TOOL_CONTRACTS,
        SUBMIT: (Findings, "Submit field_id with an exact excerpt_id from read_pdf_page, or a literal value and exact quote with its page. Omit unsupported fields."),
    }.items()
]


class ModelFailure(Exception):
    def __init__(self, code: str, retryable: bool = False):
        super().__init__(code)
        self.retryable = retryable


@dataclass(frozen=True)
class ModelReply:
    message: dict
    prompt_tokens: int
    completion_tokens: int


class CompatibleChat:
    def __init__(self, config: ModelConfig, client: httpx.Client):
        self.config = config
        self.client = OpenAI(
            api_key=config.key or "workbench-no-key",
            base_url=config.base_url,
            http_client=client,
            timeout=client.timeout,
            max_retries=0,
        )
        # Use the profile's credentials only, including on keyless compatible servers.
        self._headers = dict.fromkeys(self.client.default_headers, omit)
        self._headers.update({
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.key}" if config.key else omit,
        })
        self._supports_response_schema = True

    def complete(self, messages: list[dict]) -> ModelReply:
        body = self._request(messages, tools=TOOL_SPECS, tool_choice="auto")
        try:
            choice = self._choice(body)
            source = choice["message"]
            message = {"role": "assistant", "content": str(source.get("content") or "")[:2800]}
            calls = source.get("tool_calls") or []
            if len(calls) > 4:
                raise ValueError("Too many calls per model turn.")
            if calls:
                message["tool_calls"] = []
                ids = set()
                for call in calls:
                    call_id = call["id"]
                    function = call["function"]
                    if not re.fullmatch(r"[\w-]{1,160}", call_id) or call_id in ids:
                        raise ValueError("Invalid tool call ID.")
                    ids.add(call_id)
                    if len(function["arguments"]) > 18_000 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", function["name"]):
                        raise ValueError("Tool call exceeds protocol limits.")
                    message["tool_calls"].append({"id": call_id, "type": "function", "function": function})
            usage = body.get("usage") or {}
            return ModelReply(message, max(0, int(usage.get("prompt_tokens") or 0)), max(0, int(usage.get("completion_tokens") or 0)))
        except (KeyError, IndexError, ValueError, TypeError, AttributeError):
            raise ModelFailure("model_response_invalid") from None

    def complete_json(self, messages: list[dict]) -> str:
        return self.complete_json_reply(messages).message["content"]

    def complete_json_reply(
        self, messages: list[dict], *, max_tokens: int = 700, timeout: httpx.Timeout | None = None,
        schema: dict | None = None,
    ) -> ModelReply:
        response_format: dict = {"type": "json_object"}
        if schema is not None and self._supports_response_schema:
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": "research_reply", "strict": True, "schema": schema},
            }
        try:
            body = self._request(messages, timeout=timeout, response_format=response_format,
                                 max_tokens=max_tokens, temperature=0)
        except ModelFailure as error:
            if str(error) != "model_schema_unsupported":
                raise
            # Format validation failed before inference, so only the fallback generates tokens.
            self._supports_response_schema = False
            body = self._request(messages, timeout=timeout, response_format={"type": "json_object"},
                                 max_tokens=max_tokens, temperature=0)
        try:
            content = self._choice(body)["message"]["content"]
            if not isinstance(content, str) or len(content) > max(10_000, max_tokens * 10):
                raise ValueError("Expected bounded JSON text.")
            usage = body.get("usage") or {}
            return ModelReply({"role": "assistant", "content": content}, max(0, int(usage.get("prompt_tokens") or 0)),
                              max(0, int(usage.get("completion_tokens") or 0)))
        except (AttributeError, KeyError, IndexError, ValueError, TypeError):
            raise ModelFailure("model_response_invalid") from None

    @staticmethod
    def _choice(body: dict) -> dict:
        choice = body["choices"][0]
        reason = choice.get("finish_reason")
        if reason == "length":
            raise ModelFailure("model_output_truncated")
        if reason == "content_filter":
            raise ModelFailure("model_output_filtered")
        return choice

    def _request(self, messages: list[dict], *, timeout: httpx.Timeout | None = None, **options) -> dict:
        if self.config.is_remote:
            options["max_completion_tokens"] = options.pop("max_tokens", 900)
            if any(self.config.name == model or self.config.name.startswith(model + "-") for model in NO_REASONING_MODELS):
                # The configured Chat Completions gateway supports tool calls at effort none.
                options["reasoning_effort"] = "none"
            if any(self.config.name == model or self.config.name.startswith(model + "-")
                   for model in (*NO_REASONING_MODELS, *DEFAULT_REASONING_MODELS)):
                options.pop("temperature", None)
            if httpx.URL(self.config.base_url).host == "api.openai.com":
                options["store"] = False
        extra_body = {"thinking": {"type": "disabled"}} if self.config.disable_thinking else None
        try:
            response = self.client.chat.completions.with_raw_response.create(
                model=self.config.name, messages=messages, extra_headers=self._headers,
                extra_body=extra_body, timeout=timeout if timeout is not None else self.client.timeout, **options,
            )
            # Compatible servers may omit optional OpenAI metadata. Check the fields used by the Harness below.
            return response.http_response.json()
        except APIStatusError as error:
            status = error.status_code
            if status in {400, 422} and options.get("response_format", {}).get("type") == "json_schema":
                message = error.response.text[:4000].lower()
                if "schema" in message or "response_format" in message:
                    raise ModelFailure("model_schema_unsupported") from None
            raise ModelFailure(f"model_http_{status}", status == 429 or status >= 500) from None
        except APIConnectionError:
            raise ModelFailure("model_transport_error", True) from None
        except ValueError:
            raise ModelFailure("model_response_invalid") from None
