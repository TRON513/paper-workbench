from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import defaultdict
from threading import RLock
from uuid import NAMESPACE_URL, uuid5

import httpx
from qdrant_client import QdrantClient
from qdrant_client.http import models
from qdrant_client.http.exceptions import UnexpectedResponse

from .config import Settings
from .embeddings import EmbeddingService

from .contracts import normalize_text
from .library_store import LibraryStore

logger = logging.getLogger(__name__)


def rrf(keyword: list[dict], semantic: list[dict], limit: int) -> list[dict]:
    by_page: dict[tuple[str, int], dict] = {}
    scores: dict[tuple[str, int], float] = {}
    for channel in (keyword, semantic):
        for rank, item in enumerate(channel, 1):
            page = (item.get("version_id", ""), item["page_index"])
            by_page.setdefault(page, item)
            scores[page] = scores.get(page, 0.0) + 1 / (60 + rank)
    return [by_page[page] for page in sorted(by_page, key=lambda p: (-scores[p], p))[:limit]]


class HybridSearch:
    def __init__(self, settings: Settings, library: LibraryStore, *, client=None, embedder=None,
                 local_directory: str = "qdrant"):
        self.library = library
        self.embedder = embedder or EmbeddingService(settings)
        self.lock = RLock()
        self.client = client
        if self.client is None:
            endpoint = settings.workbench_vector_url
            if endpoint == ":memory:":
                self.client = QdrantClient(":memory:", force_disable_check_same_thread=True)
            elif endpoint == "local":
                self.client = QdrantClient(
                    path=str(settings.workbench_data_dir / local_directory), force_disable_check_same_thread=True,
                )
            elif endpoint:
                self.client = QdrantClient(url=endpoint, timeout=10, check_compatibility=False)
        suffix = hashlib.sha256(self.embedder.index_id.encode()).hexdigest()[:12]
        self.collection = f"workbench_passages_v1_{suffix}"
        self.cached: set[tuple[str, str, int]] = set()

    def close(self):
        if self.client:
            self.client.close()

    def keyword(self, project_id: str, version_id: str, query: str, limit: int) -> tuple[list[dict], str]:
        return self.library.search_passages(project_id, version_id, query, limit), "keyword"

    def search(self, project_id: str, version_id: str, query: str, limit: int) -> tuple[list[dict], str]:
        keywords = self.library.search_passages(project_id, version_id, query, min(limit * 2, 20))
        if not self.client:
            return keywords[:limit], "keyword_fallback:vector_unconfigured"
        try:
            semantic = self.semantic_passages(project_id, [version_id], query, limit)
            return rrf(keywords, semantic, limit), "hybrid"
        except (LookupError, ValueError, RuntimeError, OSError, ImportError, httpx.HTTPError, UnexpectedResponse) as error:
            # Optional retrieval degrades to FTS. Keep provider messages and keys out of stored traces.
            logger.info("Vector retrieval degraded (%s)", type(error).__name__)
            return keywords[:limit], f"keyword_fallback:{type(error).__name__}"
        except Exception as error:
            # Third-party embedding and Qdrant adapters raise provider-specific exceptions.
            logger.warning("Vector retrieval degraded (%s)", type(error).__name__)
            return keywords[:limit], f"keyword_fallback:{type(error).__name__}"

    def semantic_passages(self, project_id: str, version_ids: list[str], query: str, limit: int) -> list[dict]:
        if not self.client or not version_ids:
            return []
        revisions = {version_id: self.library.version(project_id, version_id)["text_revision"]
                     for version_id in version_ids}
        for version_id, revision in revisions.items():
            self._index(project_id, version_id, revision)
        vector = self._embed([query])[0]
        with self.lock:
            if not self.client.collection_exists(self.collection):
                return []
            results = self.client.query_points(
                collection_name=self.collection, query=vector, query_filter=self._filter(project_id, revisions),
                limit=limit * 6, with_payload=True,
            ).points

        current_revisions = {
            version_id: revision for version_id, revision in revisions.items()
            if self.library.version(project_id, version_id)["text_revision"] == revision
        }
        pages: dict[tuple[str, int], dict] = {}
        for hit in results:
            payload = hit.payload or {}
            version = payload.get("version_id")
            if (payload.get("project_id") == project_id and version in current_revisions
                    and payload.get("text_revision", 0) == current_revisions[version]):
                page = payload["page_index"]
                pages.setdefault(
                    (version, page), {"version_id": version, "page_index": page, "snippet": payload["snippet"]},
                )
        return list(pages.values())

    def _embed(self, texts: list[str]) -> list[list[float]]:
        vectors = asyncio.run(self.embedder.embed_texts(texts))
        if len(vectors) != len(texts) or not vectors or not all(vectors):
            raise ValueError("Embedding batch size does not match the inputs.")
        return vectors

    def _index(self, project_id: str, version_id: str, revision: int) -> None:
        assert self.client is not None
        key = (project_id, version_id, revision)
        with self.lock:
            if key in self.cached:
                return
            pages = self.library.full_text(project_id, version_id)
            if self.library.version(project_id, version_id)["text_revision"] != revision:
                # A repair committed while pages were loading. The next query can index the new text.
                return
            size, stride = 1150, 1000
            passages = [
                (page, offset, text[offset:offset + size])
                for page, page_text in pages
                for text in (normalize_text(page_text),)
                for offset in range(0, len(text), stride)
            ]
            exists = self.client.collection_exists(self.collection)
            if exists:
                indexed = self.client.count(
                    self.collection, count_filter=self._filter(project_id, {version_id: revision}), exact=True,
                ).count
                if indexed == len(passages):
                    self.cached.add(key)
                    return
            for batch_start in range(0, len(passages), 32):
                batch = passages[batch_start:batch_start + 32]
                vectors = self._embed([text for _, _, text in batch])
                if not exists:
                    try:
                        self.client.create_collection(self.collection, vectors_config=models.VectorParams(
                            size=len(vectors[0]), distance=models.Distance.COSINE,
                        ))
                    except UnexpectedResponse as error:
                        if error.status_code != 409:
                            raise
                    exists = True
                points = []
                for (page, offset, text), vector in zip(batch, vectors, strict=True):
                    identity = f"workbench:{project_id}:{version_id}:{page}:{offset}"
                    if revision:
                        identity += f":text:{revision}"
                    points.append(models.PointStruct(
                        id=str(uuid5(NAMESPACE_URL, identity)),
                        vector=vector,
                        payload={"project_id": project_id, "version_id": version_id, "text_revision": revision,
                                 "page_index": page, "snippet": text[:380]},
                    ))
                self.client.upsert(self.collection, points, wait=True)
            self.cached.add(key)

    @staticmethod
    def _filter(project_id: str, revisions: dict[str, int]) -> models.Filter:
        by_revision: dict[int, list[str]] = defaultdict(list)
        for version_id, revision in revisions.items():
            by_revision[revision].append(version_id)
        scope = []
        for revision, version_ids in by_revision.items():
            version = models.FieldCondition(key="version_id", match=models.MatchAny(any=version_ids))
            current: models.FieldCondition | models.Filter = models.FieldCondition(
                key="text_revision", match=models.MatchValue(value=revision),
            )
            if revision == 0:
                current = models.Filter(should=[
                    current, models.IsEmptyCondition(is_empty=models.PayloadField(key="text_revision")),
                ])
            scope.append(models.Filter(must=[version, current]))
        return models.Filter(
            must=[models.FieldCondition(key="project_id", match=models.MatchValue(value=project_id))],
            should=scope,
        )
