from __future__ import annotations

import asyncio
import sys
from functools import lru_cache

import httpx

from .config import Settings


class EmbeddingService:
    def __init__(self, settings: Settings):
        self.model = settings.workbench_embedding_model
        self.endpoint = (
            str(settings.workbench_embedding_base_url).rstrip("/")
            if settings.workbench_embedding_base_url else None
        )
        self.api_key = settings.workbench_embedding_api_key

    @property
    def index_id(self) -> str:
        # Keep the index name of existing local BGE collections.
        return f"{self.endpoint}:{self.model}" if self.endpoint else self.model

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not self.endpoint:
            return await asyncio.to_thread(
                _encode_locally, self.model, texts,
            )

        headers = {"Authorization": f"Bearer {self.api_key.get_secret_value()}"} if self.api_key else {}
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.post(
                f"{self.endpoint}/embeddings", json={"model": self.model, "input": texts}, headers=headers,
            )
            response.raise_for_status()
        records = sorted(response.json()["data"], key=lambda record: record["index"])
        if [record["index"] for record in records] != list(range(len(texts))):
            raise ValueError("Embedding indexes do not match the inputs.")
        return [record["embedding"] for record in records]


def _encode_locally(model_name: str, texts: list[str]) -> list[list[float]]:
    return _load_local_model(model_name).encode(texts, normalize_embeddings=True).tolist()


@lru_cache(maxsize=2)
def _load_local_model(name: str):
    from sentence_transformers import SentenceTransformer

    # Existing local indexes were built on CPU on macOS.
    return SentenceTransformer(name, device="cpu" if sys.platform == "darwin" else None)
