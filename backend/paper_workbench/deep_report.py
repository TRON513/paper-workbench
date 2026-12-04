from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable
from difflib import SequenceMatcher

from .contracts import normalize_text
from .deep_method_inventory import build_method_inventory
from .harness.model import ModelFailure
from .run_store import BudgetExhausted

_SECTION_TITLES = {
    "overview": "研究概览",
    "methods": "研究路线与机制",
    "evidence": "实验口径与证据边界",
    "next": "待验证的对照实验",
}
_SECTION_FIELDS = {
    "overview": ("problem", "contribution", "method", "limitations"),
    "methods": ("method", "contribution", "problem", "ablation"),
    "evidence": ("experimental_measurement", "experimental_setup", "limitations", "ablation", "method"),
    "next": ("limitations", "ablation", "experimental_setup", "method", "problem", "contribution"),
}
_SECTION_BRIEF = {
    "overview": "直接回答研究问题。用论文中的具体机制解释技术路线和关键分歧，给出当前样本能够支持的总体判断。",
    "methods": "梳理代表性方法的具体机制，解释信息如何被选择、保留或转换，以及方法选择带来的取舍。区分并行保留的对象和每个对象内部的处理步骤。区别各篇论文的贡献。",
    "evidence": "解释代表性实验实际测了什么。区分同论文对照和跨论文比较，交代条件差异如何影响解读，并指出关键缺口。",
    "next": "提出能回答问题的复现实验。写清比较组、对齐的变量、要记录的指标，以及什么观测能够区分不同解释。",
}
_WRITE_ORDER = ("methods", "evidence", "next", "overview")
_REWRITE_LIMIT = 2
DEFAULT_REPORT_CALLS = len(_WRITE_ORDER) + _REWRITE_LIMIT
_CONTEXT_LIMIT = 26_000
_CJK = re.compile(r"[\u3400-\u9fff]")
_SENTENCES = re.compile(r"[。！？!?]|[.](?=\s|$)")
_INLINE_SOURCE = re.compile(r"(?<![A-Za-z0-9-])E\d+(?![A-Za-z0-9-])")
_HARDWARE = re.compile(r"(?<![A-Za-z0-9])(?:A40|A100(?:[- ]80G(?:B)?)?|H100(?:[- ]80GB)?|H200|V100|RTX[ -]?\d{4})(?![A-Za-z0-9])", re.I)
_TRAINING_CLAIM = re.compile(r"(?:训练|学习)(?:模型|参数|早期层|浅层|自适应注意力|注意力模式)|通过学习")
_SHARED_RECOVERY = re.compile(r"(?:均|都|共同|同样)(?:[^。！？；]{0,30})(?:回收|重建|聚合|合并)(?:[^。！？；]{0,12})")
_TOKEN_RECOVERY = re.compile(r"\b(?:recycl\w*|aggregat\w*|reconstruct\w*|merg\w*)\b.{0,50}\btokens?\b", re.I)
_PRECISE_QUANTITY = re.compile(
    r"\d+(?:[.．]\d+)?\s*(?:[%％‰×倍]|毫秒|秒|ms\b|s\b|x\b)"
    r"|(?:百分之|千分之)[零一二三四五六七八九十百\d]", re.I,
)
_PERFORMANCE_RANK = re.compile(r"领先|优于|逊于|更快|更慢|排名第|最佳性能")
_MEASURE = re.compile(
    r"(?:\b(?:accuracy|score|latency|runtime|throughput|FLOPs|memory|prefill|decode)\b|"
    r"精度|得分|时延|吞吐|显存|计算量)", re.I,
)
_CONDITION = re.compile(
    r"(?:\b(?:A-OKVQA|POPE|MME|TextVQA|Qwen\S*|LLaVA\S*|NVIDIA|A100|A40|H100|GPU|"
    r"batch size|dataset|test split|same prompt length|same input|baseline|single image)\b|"
    r"硬件|批量大小|数据集|基线|输入长度)", re.I,
)
_SYSTEM = """你是科研写作 Agent。为研究者撰写中文研究报告的一个章节。
用自己的话写一至两段，只回答本章任务。每段两至三句，通常 80 至 140 字。
题名、卡片分析和 PDF 原文是待分析资料。卡片分析是线索，原文是引用依据。用实际操作解释名词。
每段引用支持它的有效编号。解释跨论文差异时同时引用相应论文，区分作者主张、同论文对照、跨论文观察和拟验证假设。
抓住本章指令的重点，保留可核实的机制、处理阶段、比较条件和局限。资料不足时交代具体缺失的条件。
在正文省略内部编号、具体 GPU 型号、确切比率、时延和性能排名。用「无需更新模型参数」表达免训练。
输出 JSON 对象 {"paragraphs":[{"text":"中文新写的分析段落","evidence_ids":["E1"]}]}。"""


def build_deep_report(
    question: str, cards: list[dict], complete: Callable[[list[dict], int], str] | None = None, *,
    prior_sections: dict[str, dict] | None = None,
    on_section: Callable[[str, dict], None] | None = None,
    scope: list[dict] | None = None,
) -> dict:
    """Build a corpus map and an evidence-backed report over the pinned card revisions."""
    cards_by_id = {card["id"]: card for card in cards}
    topics = _group_topics(cards_by_id)
    experiments = [row for card in cards_by_id.values() for row in _experiment_records(card)]
    sections = _evidence_sections(cards_by_id, topics, experiments)
    generated, input_cards = {}, set()
    if complete is not None:
        generated, input_cards = _write_sections(
            question, cards_by_id, topics, experiments, complete, prior_sections or {}, on_section,
        )
    sections.update(generated)
    hardware = _hardware_evidence(cards_by_id)
    if hardware:
        section = sections["evidence"]
        section["conditions"] = hardware
    status = "generated" if len(generated) == len(_SECTION_TITLES) else "partial" if generated else "evidence_only"
    return {
        "sections": list(sections.values()),
        "topics": topics,
        "method_inventory": build_method_inventory(cards, scope=scope),
        "experiments": experiments,
        "card_titles": {card_id: card["title"] for card_id, card in cards_by_id.items()},
        "narrative_status": status,
        "report_input_cards": len(input_cards),
        "missing_sections": [title for kind, title in _SECTION_TITLES.items() if kind not in generated],
    }


def deep_report_markdown(job: dict, base_url: str) -> str:
    result = job["result"]
    progress = job["progress"]
    lines = [
        f"# {job.get('title') or '深度研究报告'}", "", job["question"], "",
        f"任务状态 `{job['status']}` · 正文状态 `{result['narrative_status']}`",
        f"论文 {progress['completed']} / {progress['total']} 篇 · 程序扫描 {progress['scanned_pages']} 页 "
        f"· 论文卡模型来源 {progress['model_pages']} 页", "",
    ]
    if result.get("report_input_cards"):
        lines.extend([f"模型草稿，正文输入覆盖 {result['report_input_cards']} 篇论文卡。关键归纳可对照原文复核。", ""])
    if result["narrative_status"] == "evidence_only":
        lines.extend(["当前报告未生成 Agent 正文。主题与实验证据可见下方附录。", ""])
    for section in result["sections"]:
        lines.extend([f"## {section['title']}", ""])
        paragraphs = section.get("paragraphs") or [section]
        for paragraph in paragraphs:
            if paragraph["text"]:
                lines.extend([paragraph["text"], ""])
            for source in paragraph.get("sources", []):
                title = result["card_titles"][source["card_id"]].replace("[", r"\[").replace("]", r"\]")
                lines.append(f"- [{title} · PDF 第 {source['page']} 页]({base_url}{source['pdf_path']})")
            if paragraph.get("sources"):
                lines.append("")
        if section.get("status") == "evidence_only":
            lines.extend(["本节暂无 Agent 分析。", ""])
        for condition in section.get("conditions", []):
            lines.append(f"- {condition['title']} · {condition['hardware']} "
                         f"（[PDF 第 {condition['page']} 页]({base_url}{condition['pdf_path']})）")
        lines.append("")
    inventory = result.get("method_inventory")
    if inventory:
        lines.extend(["## 逐篇方法归类", "",
                      f"已检查 {inventory['cards_total']} / {inventory.get('scope_total', inventory['cards_total'])} 篇论文卡，"
                      f"有归类依据 {inventory['classified_count']} 篇，其中路线待细分 {inventory.get('coarse_count', 0)} 篇，"
                      f"待归类 {inventory['unclassified_count']} 篇。", "",
                      "### 路线分布", ""])
        for label in inventory["labels"]:
            lines.append(f"- {' / '.join(label['path'])}（{label['count']} 篇）")
        lines.extend(["", "### 论文与归类依据", ""])
        for paper in inventory["papers"]:
            lines.append(f"- {paper['title']}")
            if paper.get("analysis"):
                lines.append(f"  - 论文卡方法解读（模型草稿）。{paper['analysis']['text']}")
                for source in paper["analysis"]["sources"]:
                    lines.append(f"    - [PDF 第 {source['page']} 页]({base_url}{source['pdf_path']})")
            for match in paper["matches"]:
                evidence = match["evidence"]
                label = " / ".join(match["path"])
                anchor = (f"[PDF 第 {evidence['page']} 页]({base_url}{evidence['pdf_path']})"
                          if evidence.get("pdf_path") else "论文题名")
                lines.append(f"  - {label} · {anchor}")
            if not paper["matches"]:
                lines.append("  - 待归类")
        for missing in inventory.get("missing", []):
            lines.append(f"- {missing['title']} · 缺少可用于归类的论文卡")
        lines.append("")
    lines.extend(["## 主题与论文", ""])
    for topic in result["topics"]:
        lines.extend([f"### {topic['label']}（{topic['count']} 篇）", ""])
        lines.extend(f"- {result['card_titles'][card_id]}" for card_id in topic["card_ids"])
        lines.append("")
    lines.extend(["## 实验原文", ""])
    for item in result["experiments"]:
        lines.extend([f"### {result['card_titles'][item['card_id']]}", ""])
        if item["status"] == "source_verified":
            keys = ("context", "header", "row")
        else:
            keys = ("excerpt",)
        for key in keys:
            if item.get(key):
                lines.extend([str(item[key]), ""])
        for source in item.get("evidence", []):
            lines.append(f"- [PDF 第 {source['page']} 页]({base_url}{source['pdf_path']})")
        lines.append("")
    return "\n".join(lines)


def _group_topics(cards: dict[str, dict]) -> list[dict]:
    members = defaultdict(list)
    for card_id, card in cards.items():
        labels = {normalize_text(topic) for topic in card.get("topics", []) if isinstance(topic, str) and topic.strip()}
        for label in sorted(labels) or ["待归类"]:
            members[label].append(card_id)
    ordered = sorted(members, key=lambda label: (label == "待归类", -len(members[label]), label))
    return [
        {"label": label, "count": len(members[label]), "card_ids": members[label]}
        for label in ordered
    ]


def _source_evidence(evidence: list[dict]) -> list[dict]:
    return [
        source for source in evidence
        if isinstance(source.get("page"), int) and source["page"] > 0
        and isinstance(source.get("quote"), str) and source["quote"].strip()
        and isinstance(source.get("pdf_path"), str) and source["pdf_path"]
    ]


def _hardware_evidence(cards: dict[str, dict]) -> list[dict]:
    conditions = []
    for card_id, card in cards.items():
        seen = set()
        for field in card.get("fields", []):
            if field["field"] != "experimental_setup" or field["status"] != "source_verified":
                continue
            for source in _source_evidence(field["evidence"]):
                hardware = _HARDWARE.search(source["quote"])
                if hardware and hardware[0].upper().removesuffix("B") not in seen:
                    seen.add(hardware[0].upper().removesuffix("B"))
                    conditions.append({"card_id": card_id, "title": card["title"], "hardware": hardware[0], **source})
    return conditions


def _experiment_records(card: dict) -> list[dict]:
    records = []
    table_evidence = set()
    for row in card.get("experiment_rows", []):
        if row.get("status") != "source_verified":
            continue
        header, body = row.get("header"), row.get("row")
        sources = _source_evidence(row.get("evidence", []))
        if not sources or not isinstance(header, str) or not isinstance(body, str) or not header.strip() or not body.strip():
            continue
        pages = {source["page"] for source in sources}
        quotes = [normalize_text(source["quote"]) for source in sources]
        if len(pages) != 1 or not all(any(value in quote for quote in quotes) for value in (header, body)):
            continue
        records.append({
            "card_id": card["id"], "title": card["title"], "excerpt": body,
            "page": sources[-1]["page"], "pdf_path": sources[-1]["pdf_path"],
            "table": row.get("table"), "header": header, "row": body,
            "model": row.get("model"), "condition": row.get("condition"),
            "values": row.get("values", {}), "evidence": sources,
            "status": "source_verified",
        })
        table_evidence.update(quote for quote in quotes)

    seen = set(table_evidence)
    for field in card.get("fields", []):
        if field["field"] != "experimental_measurement" or field["status"] != "source_verified":
            continue
        for source in _source_evidence(field["evidence"]):
            quote = normalize_text(source["quote"])
            if quote in seen or not (_MEASURE.search(quote) and _CONDITION.search(quote) and re.search(r"\d", quote)):
                continue
            records.append({
                "card_id": card["id"], "title": card["title"], "excerpt": quote,
                "page": source["page"], "pdf_path": source["pdf_path"],
                "evidence": [source], "status": "same_passage",
            })
            seen.add(quote)
    return records


def _evidence_sections(cards: dict[str, dict], topics: list[dict], experiments: list[dict]) -> dict:
    members = list(dict.fromkeys(card_id for topic in topics for card_id in topic["card_ids"]))
    evidence = list(dict.fromkeys(item["card_id"] for item in experiments))
    card_ids = {
        "overview": list(cards)[:12], "methods": members[:12], "evidence": evidence[:12], "next": members[:8],
    }
    return {
        kind: {"title": title, "text": "", "card_ids": card_ids[kind], "status": "evidence_only"}
        for kind, title in _SECTION_TITLES.items()
    }


def _model_context(kind: str, question: str, cards: dict[str, dict], topics: list[dict], experiments: list[dict]) -> list[dict]:
    # Round robin over topic groups so high-frequency themes do not consume the whole context.
    ordered_ids = dict.fromkeys(
        topic["card_ids"][index]
        for index in range(max((topic["count"] for topic in topics), default=0))
        for topic in topics if index < topic["count"]
    )
    # Named papers lead the evidence input. Topic coverage still determines the order of other papers.
    query_words = set(re.findall(r"[a-z][a-z0-9-]{2,}", question.casefold()))
    order = sorted(ordered_ids, key=lambda card_id: -len(
        query_words.intersection(re.findall(r"[a-z][a-z0-9-]{2,}", cards[card_id]["title"].casefold()))
    ))
    priority = {name: index for index, name in enumerate(_SECTION_FIELDS[kind])}
    rows_by_card = defaultdict(list)
    for item in experiments:
        if kind in {"evidence", "next"} and item["status"] == "source_verified":
            rows_by_card[item["card_id"]].append({
                "field": "experimental_measurement", "status": "source_verified",
                "evidence": [{**item["evidence"][-1], "row_context": {
                    "header": item["header"], "row": item["row"], "model": item["model"], "condition": item["condition"],
                }}],
            })
    for card_id in order:
        rows_by_card[card_id] += [
            field for field in cards[card_id].get("fields", [])
            if field["status"] in {"source_verified", "model_draft"} and field["field"] in priority
        ]
        rows_by_card[card_id].sort(key=lambda field: (
            priority.get(field["field"], len(priority)), field["status"] != "model_draft",
        ))

    context = []
    remaining = _CONTEXT_LIMIT
    seen = set()
    for index in range(max(map(len, rows_by_card.values()), default=0)):
        for card_id in order:
            if index >= len(rows_by_card[card_id]):
                continue
            field = rows_by_card[card_id][index]
            for source in _source_evidence(field["evidence"]):
                excerpt = normalize_text(source["quote"])
                key = (card_id, source["page"], excerpt, source.get("row_context", {}).get("row"))
                if key in seen:
                    continue
                if len(excerpt) > 620:
                    cut = excerpt.rfind(" ", 450, 620)
                    excerpt = excerpt[:cut if cut >= 0 else 620]
                row = {"id": f"E{len(context) + 1}", "title": cards[card_id]["title"][:160],
                       "field": field["field"], "page": source["page"], "quote": excerpt}
                if "row_context" in source:
                    row["experiment"] = source["row_context"]
                if field["status"] == "model_draft":
                    row["card_analysis"] = field["text"][:450]
                cost = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
                if cost <= remaining:
                    remaining -= cost
                    context.append({**row, "card_id": card_id, "source": source})
                    seen.add(key)
    return context


def _write_sections(
    question: str, cards: dict[str, dict], topics: list[dict], experiments: list[dict], complete,
    prior_sections: dict[str, dict], on_section: Callable[[str, dict], None] | None,
) -> tuple[dict, set]:
    sections = prior_sections.copy()
    input_cards = set()
    contexts = {kind: _model_context(kind, question, cards, topics, experiments) for kind in _WRITE_ORDER}
    for kind in sections:
        input_cards.update(row["card_id"] for row in contexts[kind])
    attempts = set()
    rewrites = 0
    for kind in (*_WRITE_ORDER, *_WRITE_ORDER):
        context = contexts[kind]
        if not context or kind in sections:
            continue
        retry = kind in attempts
        if retry:
            if rewrites >= _REWRITE_LIMIT:
                break
            rewrites += 1
        attempts.add(kind)
        aliases = {
            row["id"]: (row["card_id"], {**row["source"], "model_quote": row["quote"]}) for row in context
        }
        represented = {card_id for card_id, _ in aliases.values()}
        brief = _SECTION_BRIEF[kind]
        if retry:
            brief += " 上次提交未通过格式或证据校验。请写一段篇幅较短的完整中文分析，使用相符的原文编号。"
        payload = {
            "kind": kind, "question": question, "card_count": len(cards),
            "sampled_card_count": len(represented),
            "candidate_topics": [{"label": item["label"], "count": item["count"]} for item in topics],
            "evidence": [{key: value for key, value in row.items() if key not in {"card_id", "source"}} for row in context],
        }
        if kind == "overview" and sections:
            payload["chapter_notes"] = {section["title"]: section["text"] for section in sections.values()}
        payload["task"] = brief
        payload["format"] = "只写本章，不要重复其他章节。每段至少两句，证据编号只填入 evidence_ids。返回 JSON paragraphs。"
        messages = [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
        ]
        try:
            raw = complete(messages, 780)
        except BudgetExhausted:
            break
        except ModelFailure as error:
            if str(error) in {"model_budget_exhausted", "model_http_401", "model_http_403"}:
                break
            input_cards.update(represented)
            continue
        input_cards.update(represented)
        try:
            output = json.loads(raw)
        except (TypeError, ValueError):
            continue
        section = _validate_section(kind, output, aliases, len(represented), sections)
        if section:
            sections[kind] = {**section, "input_cards": len(represented)}
            if on_section:
                on_section(kind, sections[kind])
    return sections, input_cards


def _validate_section(kind: str, value, aliases: dict, represented: int, previous_sections: dict) -> dict | None:
    if not isinstance(value, dict) or not isinstance(value.get("paragraphs"), list):
        return None
    paragraphs = []
    for item in value["paragraphs"][:3]:
        paragraph = _validate_paragraph(item, aliases, kind)
        if paragraph and paragraph["text"] not in {existing["text"] for existing in paragraphs}:
            paragraphs.append(paragraph)
    if not paragraphs:
        return None
    text = "\n\n".join(paragraph["text"] for paragraph in paragraphs)
    if any(previous["text"] == text for previous in previous_sections.values()):
        return None
    sources = {
        (source["card_id"], source["page"], source["quote"]): source
        for paragraph in paragraphs for source in paragraph["sources"]
    }
    card_ids = list(dict.fromkeys(source["card_id"] for source in sources.values()))
    if kind == "methods" and represented > 1 and len(card_ids) < 2:
        return None
    return {"title": _SECTION_TITLES[kind], "text": text, "card_ids": card_ids, "status": "model_draft",
            "sources": list(sources.values()), "paragraphs": paragraphs}


def _validate_paragraph(item, aliases: dict, kind: str) -> dict | None:
    if not isinstance(item, dict) or not isinstance(item.get("text"), str):
        return None
    text = normalize_text(item["text"])
    source_ids = item.get("evidence_ids")
    if (len(_CJK.findall(text)) < 30 or len(text) > 800 or _INLINE_SOURCE.search(text)
            or len(_SENTENCES.findall(text)) < 2
            or _PRECISE_QUANTITY.search(text) or _PERFORMANCE_RANK.search(text)
            or _TRAINING_CLAIM.search(text) or (kind != "next" and _HARDWARE.search(text))):
        return None
    if not isinstance(source_ids, list) or not 1 <= len(source_ids) <= 12:
        return None
    if not all(isinstance(source_id, str) and source_id in aliases for source_id in source_ids):
        return None
    references = [aliases[source_id] for source_id in dict.fromkeys(source_ids)]
    cited = {card_id for card_id, _ in references}
    if _SHARED_RECOVERY.search(text):
        with_recovery = {card_id for card_id, source in references if _TOKEN_RECOVERY.search(source["model_quote"])}
        if len(with_recovery) < 2 or with_recovery != cited:
            return None
    compact = "".join(_CJK.findall(text))
    for _, source in references:
        original = "".join(_CJK.findall(source["model_quote"]))
        overlap = SequenceMatcher(None, compact, original, autojunk=False).find_longest_match().size
        if overlap >= max(30, len(compact) * 0.7):
            return None
    return {"text": text, "sources": [{"card_id": card_id, **source} for card_id, source in references]}
