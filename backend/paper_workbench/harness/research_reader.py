from __future__ import annotations

import json
import re

from ..contracts import Observation, RunRequest, guides_for
from ..library_store import project_query_terms
from ..rag_retrieval import retrieval_query
from ..reporting import missing_cell
from ..run_store import BudgetExhausted
from .loop import checked_cells, research_focus
from .offline import PAPER_PATTERNS, SENTENCE_END, observations_in, window_excerpt
from .tools import PaperTools, excerpts_for

METHOD = "method methods methodology approach framework protocol procedure algorithm develops propose"
RESULTS = "results findings evaluation experiments validation measurements benchmark effect outcomes"
TIMING = "NVIDIA A40 A100 H100 RTX GPU CUDA latency time milliseconds batch size"
EFFICIENCY_TOPIC = re.compile(
    r"\b(?:gpu|hardware|cuda|prefill|latency|throughput|runtime|speedup|inference efficiency|"
    r"(?:visual |image )?token (?:pruning|compression|reduction))\b|显卡|硬件|时延|预填充|吞吐|推理效率|词元压缩",
    re.I,
)
OPERATION = re.compile(
    r"\b(?:select\w*|recycl\w*|comput\w*|scor\w*|merg\w*|aggregat\w*|rank\w*|assign\w*|"
    r"partition\w*|preserv\w*|retain\w*|allocat\w*|filter\w*|mask\w*|optimiz\w*|sparsif\w*)\b", re.I,
)
GENERIC = re.compile(r"\b(?:outperform\w*|previous (?:work|methods)|existing methods|state.of.the.art|benchmark)\b", re.I)
FIGURE_FRAGMENT = re.compile(r"(?:\b\d+\s+){4}|\(cid:\d+\)|[=\[\]]{3}")


def read_research_paper(tools: PaperTools, version: dict, request: RunRequest, followup_note: str | None,
                        *, focus_fields: dict | None = None) -> dict:
    guides = guides_for(request.skill)
    question = research_focus(request.question, followup_note)
    terms = project_query_terms(retrieval_query(question)) or project_query_terms(version["title"])
    focus = " ".join(terms[:4])[:160]
    audit = request.skill == "citation_audit"
    performance = bool(EFFICIENCY_TOPIC.search(f"{question} {version['title']}"))
    phases = (f"{METHOD} {focus}", f"{RESULTS} {focus}")
    if audit:
        phases = (" ".join(terms)[:400] or RESULTS, f"{focus} {RESULTS}")
    if focus_fields:
        field_queries = [guides[field][1] for field in focus_fields if field in guides and guides[field][1]]
        if field_queries:
            phases = (f"{field_queries[0]} {focus}", f"{field_queries[-1]} {focus} {RESULTS}")

    candidates: dict[str, list[Observation]] = {}
    read_pages: dict[int, list[str]] = {}
    reason = "not_found_in_retrieved_pages"
    try:
        for index, query in enumerate((*phases, f"{METHOD} {focus}")):
            if index == 2:
                if audit or focus_fields or request.budget.max_followups_per_paper == 0 or tools.calls + 2 > tools.tool_limit:
                    break
                followup_fields = ["method"]
                if performance and not candidates.get("hardware"):
                    query = TIMING
                    followup_fields = ["hardware", "latency_scope"]
                elif not candidates.get("result"):
                    query = f"{focus} outcomes validation findings measurements results discussion"
                    followup_fields = ["result"]
                elif any(
                    OPERATION.search(row.quote) and not FIGURE_FRAGMENT.search(row.quote)
                    and not GENERIC.search(row.quote) for row in candidates.get("method", [])
                ):
                    break
                tools.event("plan.follow_up", revision=1, fields=followup_fields, query=query)
            found = tools.invoke("search_passages", json.dumps({"query": query, "limit": 6}), f"reader-{index}-search")
            hits = found.get("matches", [])
            available = [hit for hit in hits if hit["page_index"] not in read_pages]
            if not available:
                continue
            if index != 1 and query != TIMING and not audit and not focus_fields:
                # Search rank breaks ties between main-body method candidates.
                last_method_page = max(3, (version["page_count"] + 1) // 2)
                body = [hit for hit in available if 1 < hit["page_index"] <= last_method_page]
                if body:
                    available = body
            page = available[0]["page_index"]
            result = tools.invoke("read_pdf_page", json.dumps({"page": page, "focus": query}), f"reader-{index}-read")
            windows = result.get("text_windows", [])
            read_pages[page] = windows
            for window in windows:
                for candidate in observations_in(window, page):
                    if candidate.field_id in guides and candidate.field_id not in PAPER_PATTERNS:
                        candidates.setdefault(candidate.field_id, []).append(candidate)
            for field in guides:
                if field == "claim_evidence":
                    for excerpt in excerpts_for(windows, " ".join(terms)):
                        if set(terms) & set(project_query_terms(excerpt)):
                            candidate = Observation(field_id=field, value=excerpt, quote=excerpt, page=page)
                            candidates.setdefault(field, []).append(candidate)
                    continue
                if field not in PAPER_PATTERNS:
                    continue
                for window in windows:
                    candidates.setdefault(field, []).extend(_pattern_observations(field, window, page))
    except BudgetExhausted as error:
        reason = str(error)
        tools.event("budget.exhausted", reason=reason)

    if request.skill == "field_survey" and not candidates.get("research_question"):
        for page, windows in read_pages.items():
            abstract = next((candidate for window in windows if (candidate := re.search(
                r"\babstract\b[\s:—.-]+(.{24,500})", window, re.I,
            ))), None)
            if abstract:
                excerpt = window_excerpt(abstract.group(1), 0)
                if len(excerpt) >= 12:
                    candidates["research_question"] = [_excerpt_observation("research_question", page, excerpt)]
                    break
    selected = [max(rows, key=lambda row: _rank(row, terms)) for rows in candidates.values() if rows]
    accepted = checked_cells(tools, selected, guides)
    return {"version": version, "fields": {field: accepted.get(field, missing_cell(reason)) for field in guides}}


def _pattern_observations(field: str, window: str, page: int):
    pattern = PAPER_PATTERNS[field]
    if field == "method":
        pattern = rf"(?:{pattern})|(?:{OPERATION.pattern})"
    for match in re.finditer(pattern, window, re.I):
        excerpt = window_excerpt(window, match.start(), match.end())
        if len(excerpt) >= 12:
            if field == "method" and re.search(r"\[\s*\d+(?:[\s,–-]+\d+)*\s*\]\s+(?:proposes?|uses?|introduces?)", excerpt, re.I):
                continue
            yield _excerpt_observation(field, page, excerpt)


def _excerpt_observation(field, page: int, excerpt: str) -> Observation:
    value = excerpt
    if len(value) > 240:
        # Preserve a verbatim field value and retain the longer quote separately.
        boundary = max((match.end() for match in re.finditer(r"\s+", value[:220])), default=1)
        value = value[:boundary].rstrip()
    return Observation(field_id=field, value=value, quote=excerpt, page=page)


def _rank(row: Observation, terms: list[str]) -> tuple:
    query_matches = len(set(terms).intersection(project_query_terms(row.quote)))
    if row.field_id == "method":
        operations = len({term.lower() for term in OPERATION.findall(row.quote)})
        return (not bool(FIGURE_FRAGMENT.search(row.quote)), not bool(GENERIC.search(row.quote)),
                bool(SENTENCE_END.search(row.quote)), min(operations, 3), row.page > 1, query_matches, len(row.quote))
    return (bool(SENTENCE_END.search(row.quote)), query_matches, row.page > 1, len(row.quote))
