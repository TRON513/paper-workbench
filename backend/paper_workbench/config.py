from __future__ import annotations

from pathlib import Path

from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    cors_origins_raw: str = Field(default="http://localhost:3000,http://127.0.0.1:3000", alias="CORS_ORIGINS")
    workbench_data_dir: Path = Field(default=Path("data/workbench"), alias="WORKBENCH_DATA_DIR")
    workbench_model: str | None = Field(default=None, alias="WORKBENCH_MODEL")
    workbench_model_base_url: AnyHttpUrl | None = Field(default=None, alias="WORKBENCH_MODEL_BASE_URL")
    workbench_model_api_key: SecretStr | None = Field(default=None, alias="WORKBENCH_MODEL_API_KEY")
    workbench_model_disable_thinking: bool = Field(default=False, alias="WORKBENCH_MODEL_DISABLE_THINKING")
    workbench_api_model: str = Field(default="gpt-6.1-terra", alias="WORKBENCH_API_MODEL")
    workbench_api_model_sol: str | None = Field(default=None, alias="WORKBENCH_API_MODEL_SOL")
    workbench_api_model_astra: str | None = Field(default=None, alias="WORKBENCH_API_MODEL_ASTRA")
    workbench_api_model_base_url: AnyHttpUrl | None = Field(default=None, alias="WORKBENCH_API_MODEL_BASE_URL")
    workbench_api_model_api_key: SecretStr | None = Field(default=None, alias="WORKBENCH_API_MODEL_API_KEY")
    workbench_vector_url: str | None = Field(default=None, alias="WORKBENCH_VECTOR_URL")
    workbench_embedding_model: str = Field(default="BAAI/bge-small-en-v1.5", alias="WORKBENCH_EMBEDDING_MODEL")
    workbench_embedding_base_url: AnyHttpUrl | None = Field(default=None, alias="WORKBENCH_EMBEDDING_BASE_URL")
    workbench_embedding_api_key: SecretStr | None = Field(default=None, alias="WORKBENCH_EMBEDDING_API_KEY")

    @property
    def cors_origins(self) -> list[str]:
        return [origin for item in self.cors_origins_raw.split(",") if (origin := item.strip())]


def get_settings() -> Settings:
    return Settings()
