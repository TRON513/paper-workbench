from __future__ import annotations

import hashlib
from dataclasses import dataclass

from .config import Settings
from .contracts import ModelProfile

MODEL_PROFILES: tuple[ModelProfile, ...] = ("local", "api", "api_sol", "api_astra")


@dataclass(frozen=True)
class ModelConfig:
    name: str
    base_url: str
    key: str | None
    disable_thinking: bool
    profile: ModelProfile = "local"

    @property
    def label(self) -> str:
        return self.name

    @property
    def is_remote(self) -> bool:
        return self.profile != "local"

    @property
    def signature(self) -> str:
        configuration = f"{self.name}\n{self.base_url}\n{self.disable_thinking}"
        if self.is_remote:
            configuration = f"api\n{configuration}"
        return hashlib.sha256(configuration.encode()).hexdigest()


def get_model_config(settings: Settings, profile: ModelProfile | None = None) -> ModelConfig | None:
    profile = profile or "local"
    if profile == "local":
        name, url, key = settings.workbench_model, settings.workbench_model_base_url, settings.workbench_model_api_key
        disable_thinking = settings.workbench_model_disable_thinking
    else:
        name = {
            "api": settings.workbench_api_model,
            "api_sol": settings.workbench_api_model_sol,
            "api_astra": settings.workbench_api_model_astra,
        }[profile]
        url, key = settings.workbench_api_model_base_url, settings.workbench_api_model_api_key
        disable_thinking = False
    if not name or not name.strip() or not url:
        return None
    credential = key.get_secret_value() if key else None
    if profile != "local" and url.host == "api.openai.com" and not (credential and credential.strip()):
        return None
    return ModelConfig(name, str(url).rstrip("/"), credential, disable_thinking, profile)
