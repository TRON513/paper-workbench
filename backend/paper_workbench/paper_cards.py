"""Create version-pinned research cards from archived PDF text."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from .contracts import normalize_text
from .harness.model import ModelFailure
from .library_store import LibraryStore

CARD_CONTRACT = 5
MAX_CARD_CALLS = 2

_HEADING = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*[.\s]+|[A-Z]\.\s+)?"
    r"(?P<section>abstract|introduction|related works?|background|preliminaries|"
    r"method(?:ology|s)?|our approach|proposed method|experiment(?:s and analysis|s|al settings|al results)?|evaluation|"
    r"results|ablation(?: studies| study)?|limitations?|discussion|conclusions?|references|bibliography|"
    r"appendix(?: [A-Z])?|supplementary material)\b",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[“])|(?<=[。！？])\s*")
_LAYOUT_NOISE = re.compile(
    r"\(cid:\d+\)|(?:\b\d+\s+){5}|\b\w+-\s+(?:and|with|for|the|we|our|by|in)\b|"
    r"(?:\b\d+(?:\.\d+)?%?\s+){4}|([a-z])\1{7,}",
    re.I,
)
_BIBLIOGRAPHY_NOISE = re.compile(r"(?:[A-Z]\.;\s*){2,}|(?:arXiv|[A-Z]\w+ et al\.) preprint")
_OWN_WORK = re.compile(r"\b(?:we (?:propose|introduce|design|present|use)|our (?:approach|method|framework))\b", re.I)
_NUMBERS = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s*(?:[%％‰]|ms\b|s\b|×|x\b)?", re.I)
_HAN = re.compile(r"[\u3400-\u9fff]")
_INLINE_EVIDENCE = re.compile(r"(?<![A-Za-z0-9-])E\d+(?![A-Za-z0-9-])")
_CORE_ANALYSIS = ("overview", "method", "contribution")
_METHOD_DETAIL = re.compile(r"first stage|second stage|two[- ]stage|select(?:s|ion|ed)?|preserv\w*|retain\w*|coordinate|RoPE", re.I)
_METHOD_SEQUENCE = re.compile(r"\(1\).+\(2\)|first .{1,100} then |two[- ]stage.{1,50}(?:followed by|using)", re.I)
_METHOD_BACKGROUND = re.compile(r"^(?:existing|prior|previous|conventional) (?:approaches|methods|works)", re.I)
_RESULT_LANGUAGE = re.compile(r"evaluations? (?:show|demonstrate)|original performance|benchmarks? show", re.I)
_TABLE = re.compile(r"^(?:Table|表)\s+([A-Z]?\d+(?:\.\d+)?)\s*[.:：]", re.I)
_TIMING_HEADER = re.compile(r"^Model\s+Total[- ]Time\s+GPU[- ]Memory\s+Score\s+Latency[/ ]Example\s*$", re.I)
_TIMING_ROW = re.compile(
    r"(?P<label>.+?)\s+(?P<total_time>\d+:\d{2})\s+(?P<memory>\d+(?:\.\d+)?[GM](?:B)?)\s+"
    r"(?P<score>\d+(?:\.\d+)?)\s+(?P<latency>\d+(?:\.\d+)?)\s*s",
    re.I,
)
_GPU = re.compile(r"\b(?:(?:NVIDIA|AMD)\s+)?(?:A40|A100(?:-80GB)?|H100(?:-80GB)?|H200|V100|RTX\s*\d{4}|A6000)\b", re.I)

_FIELD_SIGNALS = {
    "problem": r"\b(?:bottleneck|challeng\w*|costly|suffers? from|limited by|prohibitively|"
               r"substantial overhead|computational (?:cost|burden)|research question)\b|瓶颈|开销过高",
    "method": r"\b(?:we propose|we introduce|our (?:method|approach)|we design|we employ|two[- ]stage|"
              r"selects?|rank(?:s|ed|ing)?|merg(?:es?|ed|ing)|sparsif\w*|retains?|"
              r"aggregat\w*|prunes?|reconstructs?)\b|提出|选择|剪枝|合并",
    "contribution": r"\b(?:our (?:main )?contributions?|we contribute|we propose|we introduce|"
                    r"we develop|a novel|the first)\b|主要贡献|我们提出",
    "experimental_setup": r"\b(?:we evaluate|we conduct experiments|experimental setup|"
                          r"implementation details|dataset|checkpoint|we benchmark|single [AHV]\d+|"
                          r"A100|A40|H100|V100|batch size|inference hardware)\b|实验设置|数据集",
    "experimental_measurement": r"\b(?:results (?:show|indicate|demonstrate)|"
                                r"latency(?: reduction| decreased| is reduced)|accuracy retention|"
                                r"reduces? (?:inference|latency)|remains? comparable|"
                                r"(?:visual )?tokens retained|achieves?\s+\d|"
                                r"relative to (?:the )?baseline)\b|时延降低|保留率",
    "ablation": r"\b(?:ablation (?:study|studies|experiments?)|ablate\w*|without token recycling|"
                r"impact of each|effect of each|remove each)\b|消融",
    "limitations": r"\b(?:our (?:method|approach) (?:cannot|has limitations|fails|is limited)|"
                   r"key limitation|one limitation|limitations of our|future work|failure cases?)\b|局限性|失败案例",
    "resources": r"\b(?:github\.com/|code (?:is|will be) available|project page|"
                 r"our implementation is available)\b|代码仓库",
}
_FIELD_SECTIONS = {
    "problem": {"abstract", "introduction"},
    "method": {"abstract", "method", "methodology", "our approach", "proposed method"},
    "contribution": {"abstract", "introduction"},
    "experimental_setup": {"experiment", "experiments", "experiments and analysis", "experimental settings", "evaluation", "appendix"},
    "experimental_measurement": {"experiment", "experiments", "experiments and analysis", "experimental results", "evaluation", "results"},
    "ablation": {"ablation", "ablation study", "ablation studies"},
    "limitations": {"limitation", "limitations", "discussion", "conclusion", "conclusions"},
    "resources": {"abstract", "introduction", "appendix"},
}
_FIELD_PATTERNS = {field: re.compile(expression, re.I) for field, expression in _FIELD_SIGNALS.items()}
_TOPICS = {
    "视觉 Token 剪枝": r"(?:\b(?:prun\w*|discard\w*|sparsif\w*|dropp\w*)\b.{0,65}\b(?:visual|vision|image|multimodal)[-\s]+tokens?\b|"
                     r"\b(?:visual|vision|image)[-\s]+tokens?\b.{0,65}\b(?:prun\w*|sparsif\w*|dropp\w*)\b)",
    "Token 合并与回收": r"(?:\b(?:merg\w*|recycl\w*|aggregat\w*|reconstruct\w*)\b.{0,40}\btokens?\b|"
                      r"\btokens?\b.{0,40}\b(?:merg\w*|recycl\w*|aggregat\w*)\b)",
    "缓存复用": r"\b(?:cache reuse|reuse\w*\s+(?:the )?(?:cached|KV cache)|"
                r"reus\w*\s+cached|(?:KV cache|key[- ]value cache)\b.{0,70}\breus\w*)\b",
    "跨轮视觉 Token 复用": r"\breus\w*\s+(?:the\s+)?(?:selected\s+)?(?:vision|visual|image)\s+tokens?\b.{0,85}\bmulti[- ]turn\b",
    "注意力排序": r"\b(?:attention (?:scores?|weights?|maps?|ranking)|received attention)\b",
    "覆盖与多样性": r"\b(?:coverage maximization|local coverage|token diversity|diversity-aware|"
                   r"salien\w*.{0,30}coverage|coverage.{0,30}salien\w*)\b",
    "层内或层间压缩": r"\b(?:prun\w*|discard\w*|drop\w*|compress\w*)\b.{0,65}\b(?:at|after|before|within|across)\s+(?:the\s+)?"
                      r"(?:\w+\s+){0,3}(?:decoder\s+)?layers?\b",
}
_TOPIC_PATTERNS = {topic: re.compile(expression, re.I) for topic, expression in _TOPICS.items()}


@dataclass(frozen=True)
class Passage:
    page: int
    text: str
    section: str | None


def read_paper_card(
    library: LibraryStore, project_id: str, version: dict,
    complete: Callable[[list[dict], int], str] | None = None,
) -> dict:
    version_id = str(version["id"])
    canonical = library.version(project_id, version_id, include_organization=True)
    if any(version[key] != canonical[key] for key in ("paper_id", "sha256", "page_count")):
        raise ValueError("The PDF version no longer matches the research snapshot.")

    pages = library.full_text(project_id, version_id)
    searchable = {index: normalize_text(text) for index, text in pages}
    passages, sections = _scan_passages(pages)
    candidates = _field_candidates(passages)
    experiment_rows = _timing_tables(project_id, version_id, pages)
    fields: list[dict] = []
    model_fields: dict[str, dict] = {}
    model_pages: list[int] = []
    if complete is not None and any(candidates.values()):
        model_fields, model_pages = _model_fields(candidates, searchable, project_id, version_id, complete)
    if "overview" in model_fields:
        fields.append(model_fields["overview"])
    for field, entries in candidates.items():
        if field in model_fields:
            fields.append(model_fields[field])
        # Keep the strongest exact passages beside any model synthesis.
        chosen = entries[:2] if field in {"method", "experimental_setup", "experimental_measurement"} else entries[:1]
        for entry in chosen:
            fields.append({
                "field": field,
                "text": entry.text,
                "status": "needs_review" if _LAYOUT_NOISE.search(entry.text) else "source_verified",
                "evidence": [_evidence(project_id, version_id, entry)],
            })
    if experiment_rows:
        for row in experiment_rows[:2]:
            fields.append({
                "field": "experimental_measurement",
                "text": row["row"],
                "status": "source_verified",
                "evidence": row["evidence"],
            })
    if not fields and passages:
        passage = next((item for item in passages if len(item.text) >= 30), None)
        if passage:
            fields.append({
                "field": "source_excerpt", "text": passage.text,
                "status": "needs_review" if _LAYOUT_NOISE.search(passage.text) else "source_verified",
                "evidence": [_evidence(project_id, version_id, passage)],
            })
    topic_evidence = _topics(project_id, version_id, candidates["method"][:2] + candidates["contribution"][:2])
    found_fields = {field["field"] for field in fields}
    card = {
        "title": canonical["title"],
        "authors": canonical.get("authors", []),
        "year": canonical.get("year"),
        "venue": canonical.get("venue"),
        "doi": canonical.get("doi"),
        "arxiv_id": canonical.get("arxiv_id"),
        "version_id": version_id,
        "paper_id": str(canonical["paper_id"]),
        "sha256": canonical["sha256"],
        "page_count": canonical["page_count"],
        "scanned_pages": len(pages),
        "searchable_pages": sum(bool(text) for text in searchable.values()),
        "model_pages": model_pages,
        "sections": sections,
        "status": "generated" if model_fields else "evidence_only",
        "fields": fields,
        "missing_model_fields": [field for field in _CORE_ANALYSIS if field not in model_fields and
                                 (field == "overview" or candidates[field])],
        "missing_fields": [field for field in candidates if field not in found_fields],
        "topics": list(topic_evidence),
        "topic_evidence": topic_evidence,
        "experiment_rows": experiment_rows,
    }
    return card


def _scan_passages(pages: list[tuple[int, str]]) -> tuple[list[Passage], dict[str, list[int]]]:
    passages = []
    sections: dict[str, list[int]] = {}
    section = None
    lines_by_page = [(page, [line for line in text.splitlines() if line.strip()]) for page, text in pages]
    header_counts = Counter(
        header for _, raw in lines_by_page
        for header in {normalize_text(line).casefold() for line in raw[:3] if len(line.strip()) >= 24}
    )
    running_headers = {line for line, count in header_counts.items() if count >= 2}
    for page, raw in lines_by_page:
        lines = []

        def flush():
            if section in {"references", "bibliography", "related work", "related works"}:
                return
            for sentence in _SENTENCE.split(normalize_text(" ".join(lines))):
                for passage in _bounded_passages(sentence):
                    if len(passage) >= 26:
                        passages.append(Passage(page, passage, section))

        for index, line in enumerate(raw):
            if index < 3 and normalize_text(line).casefold() in running_headers:
                flush()
                lines.clear()
                continue
            match = _HEADING.match(line)
            if match and _is_heading(line, match):
                flush()
                lines.clear()
                section = match["section"].casefold()
                seen_pages = sections.setdefault(section, [])
                if page not in seen_pages:
                    seen_pages.append(page)
                line = line[match.end():].lstrip(" :.")
            lines.append(line)
        flush()
    return passages, sections


def classification_passages(pages: list[tuple[int, str]]) -> list[Passage]:
    passages, _ = _scan_passages(pages)
    return [passage for passage in passages
            if not _LAYOUT_NOISE.search(passage.text) and not _BIBLIOGRAPHY_NOISE.search(passage.text)]


def _is_heading(line: str, match: re.Match[str]) -> bool:
    prefix = line[:match.start("section")].strip()
    suffix = line[match.end():].strip()
    section = match["section"].casefold()
    if prefix:
        return True
    if section == "abstract":
        return True
    if section == "method" and suffix:
        return False
    return not suffix or suffix.startswith((":", "."))


def _bounded_passages(text: str) -> list[str]:
    """Split lines kept in reading order at words, retaining overlapping context."""
    if len(text) <= 620:
        return [text]
    result = []
    start = 0
    while start < len(text):
        end = min(start + 620, len(text))
        if end < len(text):
            space = text.rfind(" ", start + 400, end)
            end = space if space >= 0 else end
        result.append(text[start:end].strip())
        if end == len(text):
            break
        overlap = text.find(" ", end - 95, end)
        start = overlap + 1 if overlap >= 0 else end
    return result


def _field_candidates(passages: list[Passage]) -> dict[str, list[Passage]]:
    candidates = {field: [] for field in _FIELD_PATTERNS}
    for field, pattern in _FIELD_PATTERNS.items():
        scored = []
        seen = set()
        for passage in passages:
            if passage.text in seen or _BIBLIOGRAPHY_NOISE.search(passage.text):
                continue
            hits = len(pattern.findall(passage.text))
            if hits == 0:
                continue
            seen.add(passage.text)
            own_method = bool(_OWN_WORK.search(passage.text))
            score = (
                not bool(_LAYOUT_NOISE.search(passage.text)),
                field != "method" or not bool(_RESULT_LANGUAGE.search(passage.text)),
                field != "method" or not bool(_METHOD_BACKGROUND.search(passage.text)),
                field == "method" and bool(_METHOD_SEQUENCE.search(passage.text)),
                own_method if field in {"method", "contribution", "experimental_measurement"} else True,
                field != "method" or bool(_METHOD_DETAIL.search(passage.text)),
                field != "experimental_setup" or bool(_GPU.search(passage.text)),
                passage.section in _FIELD_SECTIONS[field],
                min(hits, 3),
                70 <= len(passage.text) <= 450,
                -passage.page,
            )
            scored.append((score, passage))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        candidates[field] = [passage for _, passage in scored[:4]]
    return candidates


def _evidence(project_id: str, version_id: str, passage: Passage) -> dict:
    quote_hash = hashlib.sha256(passage.text.encode()).hexdigest()[:16]
    return {
        "id": f"{version_id}:{passage.page}:{quote_hash}",
        "page": passage.page,
        "section": passage.section,
        "quote": passage.text,
        "pdf_path": f"/api/v1/projects/{project_id}/versions/{version_id}/pdf#page={passage.page}",
    }


def _topics(project_id: str, version_id: str, passages: list[Passage]) -> dict[str, dict]:
    result = {}
    for passage in passages:
        if _LAYOUT_NOISE.search(passage.text):
            continue
        for topic, pattern in _TOPIC_PATTERNS.items():
            if topic not in result and pattern.search(passage.text):
                result[topic] = _evidence(project_id, version_id, passage)
    return result


def _timing_tables(project_id: str, version_id: str, pages: list[tuple[int, str]]) -> list[dict]:
    """Recognize the explicit timing table layout while retaining raw values and page proofs."""
    result = []
    for page, text in pages:
        lines = [line for line in text.splitlines() if line.strip()]
        table = None
        for index, line in enumerate(lines):
            caption = _TABLE.match(line.strip())
            if caption:
                table = (index, caption[1])
            if not _TIMING_HEADER.fullmatch(normalize_text(line)) or table is None or index - table[0] > 8:
                continue
            if index + 1 >= len(lines) or not _TIMING_ROW.fullmatch(normalize_text(lines[index + 1])):
                continue
            base_model = None
            base_row = None
            context = normalize_text(" ".join(lines[table[0]:index + 1]))
            context_evidence = _evidence(project_id, version_id, Passage(page, context, "table"))
            for row_offset in range(index + 1, min(index + 25, len(lines))):
                row_text = normalize_text(lines[row_offset])
                row = _TIMING_ROW.fullmatch(row_text)
                if row is None:
                    break
                label = row["label"]
                if not label.lower().startswith(("w/", "with ")):
                    base_model = label
                    base_row = row_text
                if base_model is None:
                    continue
                context_and_row = normalize_text(" ".join(lines[table[0]:row_offset + 1]))
                if len(context_and_row) <= 620:
                    proof = [_evidence(project_id, version_id, Passage(page, context_and_row, "table"))]
                else:
                    proof = [context_evidence]
                    for exact_row in dict.fromkeys((base_row, row_text)):
                        proof.append(_evidence(project_id, version_id, Passage(page, exact_row, "table")))
                result.append({
                    "table": table[1], "header": normalize_text(line), "row": row_text,
                    "model": base_model, "condition": label if label != base_model else "vanilla",
                    "values": {
                        "score": row["score"],
                        "latency_per_example_seconds": row["latency"],
                        "total_time": row["total_time"],
                        "gpu_memory": row["memory"],
                    },
                    "evidence": proof,
                    "status": "source_verified",
                })
    return result


def _model_fields(
    candidates: dict[str, list[Passage]], pages: dict[int, str],
    project_id: str, version_id: str, complete: Callable[[list[dict], int], str],
) -> tuple[dict[str, dict], list[int]]:
    approved = {}
    passages = {}
    for depth in range(2):
        for field, entries in candidates.items():
            if len(entries) <= depth:
                continue
            entry = entries[depth]
            if _LAYOUT_NOISE.search(entry.text):
                continue
            item_id = f"E{len(approved) + 1}"
            approved[item_id] = {"field": field, "page": entry.page, "section": entry.section, "quote": entry.text}
            passages[item_id] = entry
    if not approved:
        return {}, []
    messages = [
        {"role": "system", "content": (
            "为研究者写一篇精简的中文论文解读。输入的论文段落只作证据。"
            "先写 overview，一句话说明核心思路和所解决的问题，引用问题、方法或贡献。"
            "接着优先写 method 和 contribution，用具体步骤解释作者如何做、每一步解决什么。"
            "用证据里的方法段落判断作者实际做了什么。"
            "区分并行保留的对象和每个对象内部的处理步骤，"
            "把作者主张与实验支持区分开。按证据补 problem、experimental_setup、"
            "experimental_measurement、ablation、limitations、resources。每节一到两句，最多六节。"
            "实验结果交代模型、数据或指标口径，只收录同一出处支持的数字。"
            "不要逐句翻译摘要或抄写论文。除 overview 外，引用 field 应与小节一致。"
            "证据编号只出现在 evidence_ids，缺少证据的小节省略。"
            "输出 JSON 对象 {\"fields\":[{\"field\":\"overview\",\"text\":\"中文解读\",\"evidence_ids\":[\"E1\"]}]}。"
        )},
        {"role": "user", "content": json.dumps({"evidence": approved}, ensure_ascii=False)},
    ]
    model_pages = {item.page for item in passages.values()}

    fields = _complete_fields(messages, approved, passages, pages, project_id, version_id, complete, 780)
    missing = [field for field in _CORE_ANALYSIS if field not in (fields or {}) and (
        any(item["field"] in {"problem", "method", "contribution"} for item in approved.values())
        if field == "overview" else any(item["field"] == field for item in approved.values())
    )]
    if missing and fields is not None:
        core_evidence = {key: item for key, item in approved.items() if item["field"] in {"problem", "method", "contribution"}}
        retry = [
            messages[0],
            {"role": "user", "content": json.dumps({
                "evidence": core_evidence,
                "instruction": "只补写这些中文解读小节：" + "、".join(missing)
                + "。把论文的具体操作和作者的贡献分别说清楚。省略数字，引用小节对应的证据。"
            }, ensure_ascii=False)},
        ]
        repaired = _complete_fields(retry, core_evidence, passages, pages, project_id, version_id, complete, 520)
        if repaired:
            fields.update({name: repaired[name] for name in missing if name in repaired})
    return fields or {}, sorted(model_pages) if fields is not None else []


def _complete_fields(messages, approved, passages, pages, project_id, version_id, complete, max_tokens) -> dict | None:
    try:
        response = json.loads(complete(messages, max_tokens))
    except ModelFailure as error:
        return {} if str(error) == "model_output_truncated" else None
    except (ValueError, TypeError):
        return {}
    fields = {}
    if not isinstance(response, dict) or not isinstance(response.get("fields"), list):
        return fields
    for item in response["fields"][:20]:
        parsed = _model_field(item, approved, passages, pages, project_id, version_id)
        if parsed is not None:
            fields.setdefault(parsed["field"], parsed)
    return fields


def _model_field(item, approved, passages, pages, project_id, version_id) -> dict | None:
    if not isinstance(item, dict):
        return None
    field, text, ids = item.get("field"), item.get("text"), item.get("evidence_ids")
    if not isinstance(field, str) or (field not in _FIELD_PATTERNS and field != "overview"):
        return None
    if not isinstance(text, str) or not isinstance(ids, list) or not 1 <= len(ids) <= 4:
        return None
    text = normalize_text(text)
    if len(_HAN.findall(text)) < 10 or len(text) > 450 or _INLINE_EVIDENCE.search(text):
        return None
    source_fields = {"problem", "method", "contribution"} if field == "overview" else {field}
    if not all(isinstance(key, str) and key in approved and approved[key]["field"] in source_fields for key in ids):
        return None
    sources = [passages[key] for key in dict.fromkeys(ids)]
    if any(source.text not in pages[source.page] for source in sources):
        return None
    if any(text in source.text or source.text in text for source in sources):
        return None
    numbers = {normalize_text(number).casefold() for number in _NUMBERS.findall(text)}
    supported = {normalize_text(number).casefold() for source in sources for number in _NUMBERS.findall(source.text)}
    if not numbers.issubset(supported):
        return None
    return {
        "field": field, "text": text, "status": "model_draft",
        "evidence": [_evidence(project_id, version_id, source) for source in sources],
    }
