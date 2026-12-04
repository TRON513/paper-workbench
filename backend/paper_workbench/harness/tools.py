from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from typing import Annotated

from pydantic import Field, StringConstraints, ValidationError

from ..contracts import StrictModel, normalize_text
from ..library_store import LibraryStore
from ..run_store import BudgetExhausted, Lease, RunStore

SearchText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]


class SearchArgs(StrictModel):
    query: SearchText
    limit: int = Field(default=4, ge=1, le=6)


class ReadArgs(StrictModel):
    page: int = Field(ge=1)
    focus: SearchText | None = None


TOOL_CONTRACTS = {
    "search_passages": (SearchArgs, "Find pages for a field by keyword or hybrid RAG. Use short English experimental terms."),
    "read_pdf_page": (ReadArgs, "Read original PDF text. Supply a focus to select windows from a very long page."),
}


def page_windows(text: str, focus: str | None) -> list[str]:
    text = normalize_text(text)
    width = 1350
    if len(text) <= 3 * width:
        return [text]
    if not focus:
        return [text[:width], text[width:2 * width], text[-width:]]
    terms = list(dict.fromkeys(re.findall(r"[^\W_]+", focus.casefold())))[:12]
    if not terms:
        return [text[:width]]
    pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b", flags=re.I)
    matches = list(pattern.finditer(text))
    starts = {max(0, min(len(text) - width, hit.start() - width // 3)) for hit in matches}
    ranked = sorted(starts, key=lambda start: (-len(set(pattern.findall(text[start:start + width].lower()))), start))
    chosen = []
    for start in ranked:
        if all(abs(start - previous) >= width // 2 for previous in chosen):
            chosen.append(start)
            if len(chosen) == 3:
                break
    return [text[start:start + width] for start in sorted(chosen)] or [text[:width]]


def excerpts_for(windows: list[str], focus: str | None) -> list[str]:
    terms = set(re.findall(r"[a-z0-9]+", (focus or "").lower())) - {"a", "the", "after", "and", "of", "in"}
    chunks = []
    for window in windows:
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z(])", window):
            words = sentence.split()
            for start in range(0, len(words), 27):
                excerpt = " ".join(words[start:start + 32])[:240]
                if len(excerpt) >= 12:
                    chunks.append(excerpt)
    # Prefer windows containing several focus terms and keep the underlying text intact.
    ranked = sorted(dict.fromkeys(chunks), key=lambda item: -len(terms & set(re.findall(r"[a-z0-9]+", item.lower()))))
    return ranked[:6]


class PaperTools:
    def __init__(
        self, library: LibraryStore, runs: RunStore, lease: Lease, project_id: str, version_id: str,
        tool_limit: int, global_limit: int, search: Callable[[str, str, str, int], tuple[list[dict], str]],
    ):
        self.library = library
        self.runs = runs
        self.lease = lease
        self.project_id = project_id
        self.version_id = version_id
        self.tool_limit = tool_limit
        self.global_limit = global_limit
        self.search = search
        self.calls = 0
        self.seen: dict[int, list[str]] = {}
        self.excerpts: dict[str, tuple[int, str]] = {}

    def event(self, event: str, **details) -> None:
        self.runs.record(self.lease, event, {"version_id": self.version_id, **details})

    def invoke(self, name: str, arguments: str, call_id: str) -> dict:
        if self.calls >= self.tool_limit:
            raise BudgetExhausted("tool_budget_exhausted")
        self.runs.reserve(self.lease, "tool", self.global_limit)
        self.calls += 1
        self.event("tool.call", name=name, call_id=call_id, arguments=arguments[:480])
        try:
            if name == "search_passages":
                request = SearchArgs.model_validate_json(arguments)
                hits, source = self.search(self.project_id, self.version_id, request.query, request.limit)
                pages = [hit["page_index"] for hit in hits]
                self.event("tool.result", name=name, call_id=call_id, pages=pages, retrieval=source)
                return {"matches": hits, "retrieval": source}
            if name == "read_pdf_page":
                request = ReadArgs.model_validate_json(arguments)
                page = self.library.read_pdf_page(self.project_id, self.version_id, request.page)
                windows = page_windows(page["text"], request.focus)
                seen = self.seen.setdefault(request.page, [])
                seen.extend(window for window in windows if window not in seen)
                excerpts = []
                for quote in excerpts_for(windows, request.focus):
                    digest = hashlib.sha256(quote.encode()).hexdigest()[:12]
                    excerpt_id = f"p{request.page}-{digest}"
                    self.excerpts[excerpt_id] = (request.page, quote)
                    excerpts.append({"excerpt_id": excerpt_id, "quote": quote})
                self.event("tool.result", name=name, call_id=call_id, pages=[request.page], chars=sum(map(len, windows)))
                return {"page": request.page, "excerpts": excerpts, "text_windows": windows}
            raise ValueError("Unknown tool.")
        except (ValidationError, LookupError, ValueError) as error:
            message = "Invalid tool arguments." if isinstance(error, ValidationError) else str(error)
            self.event("tool.error", name=name, call_id=call_id, message=message)
            return {"error": message}
