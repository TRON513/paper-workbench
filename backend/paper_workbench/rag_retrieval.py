from __future__ import annotations

import logging
import re
from threading import Lock
from typing import TYPE_CHECKING
from uuid import UUID

from .config import Settings
from .contracts import normalize_text
from .library_store import LibraryStore, project_query_terms

if TYPE_CHECKING:
    from .retrieval import HybridSearch

logger = logging.getLogger(__name__)
QUOTE_LIMIT = 700


_ZH_QUERY_TERMS = {
    "显卡": "GPU NVIDIA", "硬件": "GPU hardware", "使用什么卡": "GPU hardware",
    "速度": "latency speedup", "推理": "inference", "时延": "latency", "延迟": "latency",
    "吞吐": "throughput", "显存": "memory", "解码": "decoding", "预填充": "prefill",
    "裁剪": "pruning", "剪枝": "pruning", "保留": "retained", "预算": "budget",
    "精度": "accuracy", "数据集": "benchmark dataset", "评测": "evaluation benchmark",
    "基线": "baseline", "方法": "method", "对比": "comparison",
}


def retrieval_query(question: str) -> str:
    expansions = " ".join(terms for phrase, terms in _ZH_QUERY_TERMS.items() if phrase in question)
    return f"{question} {expansions}".strip()


class RagRetriever:
    def __init__(self, settings: Settings, library: LibraryStore):
        self.settings = settings
        self.library = library
        self._hybrid: HybridSearch | None = None
        self._lock = Lock()

    def close(self) -> None:
        with self._lock:
            if self._hybrid is not None:
                self._hybrid.close()
                self._hybrid = None

    def search(
        self,
        project_id: str,
        version_ids: list[str | UUID] | None,
        query: str,
        top_k: int,
        retrieval: str,
    ) -> tuple[list[dict], str]:
        pinned = [str(version_id) for version_id in version_ids] if version_ids is not None else None
        scope = self.library.search_scope(str(project_id), pinned)
        eligible = list(scope)
        keyword = self.library.search_project_passages(str(project_id), eligible, query, 3 * top_k)
        candidates, actual = keyword, "keyword"
        if retrieval == "hybrid":
            candidates, actual = self._search_hybrid(str(project_id), eligible, query, top_k, keyword)

        named_hits = []
        if pinned is None:
            # Papers that mention another method often outrank that method's own PDF.
            for version_id, title in scope.items():
                if self._names_paper(query, title):
                    named_hits.extend(self.library.search_project_passages(str(project_id), [version_id], query, 1))

        sources = []
        seen: set[tuple[str, int]] = set()
        for hit in [*named_hits, *candidates]:
            version_id, page = hit["version_id"], hit["page_index"]
            if version_id not in scope or (version_id, page) in seen:
                continue
            try:
                original = self.library.read_pdf_page(str(project_id), version_id, page)["text"]
            except LookupError:
                continue
            quote = self._quote(original, hit.get("quote") or hit.get("snippet", ""), query)
            if quote:
                sources.append({"version_id": version_id, "title": scope[version_id], "page": page, "quote": quote})
                seen.add((version_id, page))
            if len(sources) == top_k:
                break
        return sources, actual

    @staticmethod
    def _names_paper(query: str, title: str) -> bool:
        if len(title) > 12 and title.casefold() in query.casefold():
            return True
        alias, separator, _ = title.partition(":")
        if not separator or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{2,39}", alias):
            return False
        pattern = rf"(?<![A-Za-z0-9-]){re.escape(alias)}(?![A-Za-z0-9-])"
        return re.search(pattern, query, re.IGNORECASE) is not None

    def _search_hybrid(
        self, project_id: str, version_ids: list[str], query: str, top_k: int, keyword: list[dict],
    ) -> tuple[list[dict], str]:
        if not self.settings.workbench_vector_url:
            return keyword, "keyword_fallback:vector_unconfigured"
        if not version_ids or not project_query_terms(query):
            return keyword, "hybrid"
        try:
            from .retrieval import HybridSearch, rrf

            with self._lock:
                if self._hybrid is None:
                    self._hybrid = HybridSearch(self.settings, self.library, local_directory="rag-qdrant")
                client = self._hybrid
            semantic = client.semantic_passages(project_id, version_ids, query, 2 * top_k)
            return rrf(keyword, semantic, 3 * top_k), "hybrid"
        except ImportError:
            return keyword, "keyword_fallback:hybrid_unavailable"
        except Exception as error:
            logger.warning("Project semantic retrieval degraded (%s)", type(error).__name__)
            return keyword, f"keyword_fallback:{type(error).__name__}"

    @staticmethod
    def _quote(original: str, candidate: str, query: str) -> str:
        text = normalize_text(original)
        excerpt = normalize_text(candidate)
        offset = text.find(excerpt) if excerpt else -1
        if offset >= 0:
            leading_context = max(0, QUOTE_LIMIT - len(excerpt)) // 4
            start = max(0, offset - leading_context)
            return text[start:start + QUOTE_LIMIT].strip()

        # A BM25 snippet can concatenate terms across marked gaps. In that case,
        # choose one contiguous page window around a literal query term.
        terms = project_query_terms(query)
        pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, terms)) + r")(?!\w)", re.IGNORECASE) if terms else None
        match = pattern.search(text) if pattern else None
        start = max(0, match.start() - QUOTE_LIMIT // 3) if match else 0
        return text[start:start + QUOTE_LIMIT].strip()
