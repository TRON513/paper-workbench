from __future__ import annotations

import json
import re
from itertools import count

from ..contracts import Observation, PAPER_GUIDES
from ..run_store import BudgetExhausted
from .tools import PaperTools

SENTENCE_END = re.compile(r"(?:[.!?](?=\s+[A-Z“(\"\[]|$)|[。！？])")

# Extract only explicit phrases and table labels. Each match becomes a review candidate.
RULES = {
    "budget": [
        (r"(?:final (?:number of )?(?:visual )?tokens|(?:visual )?tokens (?:at|after) the final layer)\s*[:=]\s*(\d+)", "final_count"),
        (r"(?:cross-layer average|average (?:per|across) layer[s]?) (?:number of )?(?:visual )?tokens\s*[:=]\s*(\d+)", "cross_layer_average"),
        (r"(?:prune|remove|filter out|discard)(?:d|s)?\s+(\d+(?:\.\d+)?\s*%)\s+(?:of (?:the )?)?(?:image|visual) tokens", "pruned_fraction"),
        (r"retain(?:s|ed|ing)?\s+(\d+(?:\.\d+)?\s*%)\s+(?:of (?:the )?)?(?:image|visual) tokens", "retained_fraction"),
    ],
    "backbone": [(r"\b(LLaVA(?:-1\.5)?-(?:7|13)B|Qwen[\d.]*-VL(?:-[\w.-]+)?)\b", None)],
    "hardware": [(r"\b((?:NVIDIA\s+)?(?:A100(?:[- ]80GB)?|H100|A6000|A40|RTX\s*\d{4}|V100))(?:\s+GPU)?\b", None)],
    "batch_size": [(r"\bbatch\s*size\s*(?:(?:of|is|was|to)\s+|[:=]\s*)(\d+)\b", None)],
    "initial_tokens": [(r"\b(?:initial|original|unpruned) (?:number of )?(?:visual|image) tokens\s*[:=]\s*(\d+)\b", None)],
    "pruning_boundary": [(r"(?:prun\w*|filter\w*|remov\w*)[^.;]{0,110}?\b((?:after|at) (?:the )?layer\s+\d+)", None)],
    "latency": [
        (r"(?:latency|CUDA time)\s*(?:estimated\s*)?(?:of|was|=|:)\s*(\d+(?:\.\d+)?\s*(?:ms|s|seconds?))\b", None),
        (r"latency\s*(?:\(CUDA time\))?\s*(?:can\s*)?(?:decreases?|reduced|decrease|reduction)\s+by\s+(\d+(?:\.\d+)?\s*%)", None),
    ],
    "latency_scope": [
        (r"\b(prefill)\s+(?:latency|time|phase)", "prefill"),
        (r"\b(decode|decoding)\s+(?:latency|time|phase)", "decode"),
        (r"\b(end-to-end)\s+(?:latency|time)", "end_to_end"),
        (r"\b(vision encoder)\s+(?:latency|time)", "vision_encoder"),
    ],
    "latency_metric": [(r"\blatency\s*\((CUDA time)\)", None), (r"\b(Latency/Example)\b", None)],
    "attention_backend": [(r"(?:using|with|uses)\s+(FlashAttention(?:-?[23])?|SDPA|eager attention)\b", None)],
    "benchmark": [(r"(?:evaluat\w+|test\w+|latency experiment)\s+on\s+(A-OKVQA|POPE|TextVQA|MME|VQAv2|MMBench)\b", None)],
    "accuracy_metric": [(r"(?:accuracy metric|metric used for accuracy)\s*[:=]\s*(accuracy|F1|exact match)\b", None)],
    "accuracy": [
        (r"\b(?:keeping|maintaining|retaining)\s+(\d+(?:\.\d+)?\s*%)\s+(?:of (?:the )?)?accuracy\b", None),
        (r"\baccuracy\s*(?:of|was|=|:)\s*((?!100(?:\.0+)?\s*%)\d+(?:\.\d+)?\s*%)", None),
    ],
    "baseline": [(r"(?:compare\w* (?:with|to)|relative to)\s+(?:the\s+)?(vanilla\s+[\w.-]+|unpruned\s+[\w.-]+)\b", None)],
    "budget_denominator": [(r"(?:budget denominator|layer average denominator)\s*[:=]\s*(all layers|decoder layers|original visual tokens)", None)],
}

INITIAL = (
    "prefill CUDA latency NVIDIA hardware GPU batch size",
    "LLaVA filter out image tokens after layer",
    "visual tokens budget layer prune retained average fraction",
    "LLaVA backbone benchmark accuracy dataset A-OKVQA POPE",
    "baseline FlashAttention throughput Table evaluation benchmark",
)
FOLLOWUPS = (
    "appendix efficiency evaluation inference latency hardware CUDA experimental settings",
    "ablation appendix final tokens average layer pruning denominator schedule",
    "supplementary benchmark accuracy batch size attention configuration",
)


def collect_offline(tools: PaperTools, focus: str, followups: int, *, fields: dict | None = None) -> tuple[list[Observation], str]:
    observations: dict[str, Observation] = {}
    calls = count(1)
    read = set()
    # The demonstration accepts explicit short English instructions as a lexical seed.
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9-]{2,}", focus)
    seed = " ".join(words[:10])
    if fields:
        primary_queries = tuple(query for _, query in fields.values())
        followup_queries = tuple(f"{query} appendix supplementary" for _, query in fields.values())[:followups]
    else:
        primary_queries = ((seed,) if seed else ()) + INITIAL
        followup_queries = FOLLOWUPS[:followups]
    queried_fields = fields or RULES
    primary = len(primary_queries)
    try:
        for index, query in enumerate(primary_queries + followup_queries):
            if fields and set(queried_fields) <= observations.keys():
                break
            if index >= primary:
                missing = [field_id for field_id in queried_fields if field_id not in observations]
                tools.event("plan.follow_up", revision=index - primary + 1, fields=missing, query=query)
            found = tools.invoke("search_passages", json.dumps({"query": query, "limit": 4}), f"offline-{next(calls)}")
            for match in found.get("matches", []):
                page = match["page_index"]
                if (page, index >= primary) in read:
                    continue
                read.add((page, index >= primary))
                result = tools.invoke("read_pdf_page", json.dumps({"page": page, "focus": query}), f"offline-{next(calls)}")
                for window in result.get("text_windows", []):
                    for candidate in observations_in(window, page):
                        if candidate.field_id in queried_fields:
                            observations.setdefault(candidate.field_id, candidate)
                break
    except BudgetExhausted as error:
        tools.event("budget.exhausted", reason=str(error))
        return list(observations.values()), str(error)
    return list(observations.values()), "not_found_in_retrieved_pages"


def observations_in(window: str, page: int):
    for field_id, regexes in RULES.items():
        for pattern, interpretation in regexes:
            match = re.search(pattern, window, flags=re.I)
            if match is None:
                continue
            quote = window_excerpt(window, match.start(), match.end())
            if len(quote) < 12 or len(match[1]) > 240:
                continue
            yield Observation(
                field_id=field_id, value=match[1], page=page, quote=quote,
                budget_kind=interpretation if field_id == "budget" else None,
                latency_scope=interpretation if field_id == "latency_scope" else None,
            )
            break


def window_excerpt(text: str, start: int, match_end: int | None = None) -> str:
    boundaries = [match.end() for match in SENTENCE_END.finditer(text)]
    previous = max((boundary for boundary in boundaries if boundary <= start), default=0)
    required_end = match_end if match_end is not None else start + 12
    for end in boundaries:
        if required_end <= end and 12 <= end - previous <= 620:
            return text[previous:end].strip()
    # Table rows often have no sentence punctuation. Retain whole words around the match.
    lower_bound = previous if len(text[previous:].strip()) >= 12 else 0
    begin = max(lower_bound, start - 70)
    space = text.rfind(" ", lower_bound, begin)
    begin = space + 1 if space >= 0 else lower_bound
    end = min(len(text), begin + 600)
    if end < len(text):
        stop = text.rfind(" ", required_end, end)
        if stop >= 0:
            end = stop
    return text[begin:end].strip()


PAPER_PATTERNS = {
    "research_question": r"(?:we (?:investigate|study|ask|address|examine)|this (?:work|paper) (?:investigates|addresses|studies)|challenge|bottleneck)",
    "method": r"(?:we (?:propose|introduce|present|develop)|our (?:approach|framework|method))",
    "dataset": r"(?:we (?:evaluate|test|conduct experiments)|(?:evaluated|tested) on|benchmark suite)",
    "result": r"(?:our (?:results|experiments) (?:show|demonstrate|indicate)|(?:improv\w*|reduc\w*|achiev\w*)[^.]{0,85}\d+\s*%)",
    "limitations": r"(?:our (?:approach|framework|method|study) (?:is limited|has limitations|fails|cannot)|a key limitation|one limitation|limitations of our)",
    "resources": r"(?:(?:our |the )?(?:code|source code|implementation|dataset) (?:is|will be) (?:publicly )?available|our project page)",
}


def collect_paper_review(tools: PaperTools, focus: str, followups: int, *, fields: dict | None = None) -> tuple[list[Observation], str]:
    calls = count(1)
    observations: dict[str, Observation] = {}
    seed = " ".join(re.findall(r"[a-zA-Z][a-zA-Z0-9-]{3,}", focus)[:4])
    prefixes = (seed, "appendix supplementary", "discussion conclusion", "evaluation experiments")
    guides = fields or PAPER_GUIDES
    try:
        for round_index in range(followups + 1):
            missing = [field for field in guides if field not in observations]
            if not missing:
                break
            if round_index:
                tools.event("plan.follow_up", revision=round_index, fields=missing)
            for field in missing:
                query = f"{prefixes[round_index]} {guides[field][1]}".strip()
                results = tools.invoke("search_passages", json.dumps({"query": query}), f"offline-{next(calls)}")
                matches = results.get("matches", [])[round_index:round_index + 1]
                if not matches:
                    continue
                page = matches[0]["page_index"]
                result = tools.invoke("read_pdf_page", json.dumps({"page": page, "focus": query}), f"offline-{next(calls)}")
                for window in result.get("text_windows", []):
                    matched = re.search(PAPER_PATTERNS[field], window, flags=re.I)
                    if matched is None:
                        continue
                    sentence_end = min(len(window), matched.end() + 145)
                    stop = window.find(". ", matched.end(), sentence_end)
                    end = stop + 1 if stop >= 0 else sentence_end
                    # Keep verification exact by retaining the original substring and ending at a word boundary.
                    excerpt = window[matched.start():end].strip()
                    if end < len(window) and stop < 0:
                        excerpt = excerpt.rsplit(maxsplit=1)[0]
                    if len(excerpt) >= 12:
                        observations[field] = Observation(field_id=field, value=excerpt, page=page, quote=excerpt)
                        break
    except BudgetExhausted as error:
        tools.event("budget.exhausted", reason=str(error))
        return list(observations.values()), str(error)
    return list(observations.values()), "not_found_in_retrieved_pages"
