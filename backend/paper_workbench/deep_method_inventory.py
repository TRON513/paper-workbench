"""Build an auditable method inventory from the full set of pinned paper cards."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from .contracts import normalize_text
from .hallucination_taxonomy import hallucination_matches, survey_evidence

if TYPE_CHECKING:
    from .paper_cards import Passage


_VISUAL = "视觉 Token 压缩"
_ARCHITECTURE = "模型结构压缩"
_STUDY = "综述与实证研究"
_COARSE = "路线待细分"
_REREAD_ROUTES = {_COARSE, "成因与诊断"}
_EMPIRICAL = re.compile(
    r"\b(?:we (?:systematically )?(?:study|investigate|analyze)|we conduct (?:a |an )?(?:systematic |empirical )?study)\b"
    r".{0,100}\b(?:visual token (?:pruning|information|redundancy)|token pruning.{0,30}random)\b",
)
_VISUAL_MODEL = re.compile(r"\b(?:vision[- ]language|multimodal|multi[- ]modal|vlms?|lvlms?|mllms?)\b|视觉语言|多模态")
_VISUAL_SCOPE = re.compile(
    r"\b(?:visual|vision|multimodal)\b.{0,40}\btokens?\b|"
    r"\btokens?\b.{0,120}\b(?:vlms?|lvlms?|mllms?|vision.language|multimodal)\b|"
    r"\b(?:vlms?|lvlms?|vision.language|mllms?)[- :].{0,70}\btokens?\b|视觉.{0,10}(?:token|词元)",
    re.I,
)
_COMPRESSION = re.compile(
    r"\b(?:prun\w*|compress\w*|reduc\w*|condens\w*|merg\w*|sparsif\w*|"
    r"dropping|remov\w*|eliminat\w*|token resolution)\b|剪枝|压缩|筛选",
    re.I,
)
_EXPLICIT_COMPRESSION = re.compile(
    r"\b(?:prun\w*|compress\w*|condens\w*|merg\w*|sparsif\w*|dropping|token resolution)\b|"
    r"\breduc\w*\s+(?:the\s+)?(?:(?:number|count|budget)\s+of\s+)?"
    r"(?:(?:visual|image|vision)\s+)?tokens?\b|剪枝|压缩",
    re.I,
)
_EFFICIENCY = re.compile(
    r"\b(?:accelerat\w*|latency|throughput|flops|computational (?:cost|overhead)|token budget)\b|加速|时延|计算量",
)
_OWN = re.compile(
    r"\b(?:(?:we(?: further| also)?|this (?:study|work|paper))\s+"
    r"(?:proposes?|introduces?|presents?|designs?|develops?|formulates?|constructs?|surveys?|"
    r"amplif\w*|reweight\w*|adjust\w*|select\w*|appl\w*|identif\w*|"
    r"(?:systematically )?(?:reviews?|investigates?|studies|analy[sz]es?))|"
    r"we study|this (?:systematic )?survey|"
    r"our\s+(?:approach|method|framework|algorithm|strategy|contributions?|"
    r"(?:[a-z-]+ ){1,5}module))\b|本文(?:提出|设计|构造)",
    re.I,
)
_OTHER = re.compile(
    r"\b(?:prior work|existing(?: [\w-]+){0,5} methods?|previous work|baselines?|competing methods?|"
    r"comparison with|compared (?:with|to)|outperform\w*|unlike|in contrast to|"
    r"as proposed by|introduced by|mainstream vlms?|latest vlms?|rather than|instead of|"
    r"without|differs? from|(?:combined|integrated) with|"
    r"implementation (?:with|details of)|is optional|compare\w*|often rely on|such as vcd)\b|已有方法|既有方法|对照方法|基线",
    re.I,
)
_RELEVANT_FIELDS = {"method", "contribution", "overview"}
_CLASSIFICATION_FIELDS = _RELEVANT_FIELDS | {"problem"}
_SCOPE_SECTIONS = {"abstract", "introduction"}
_EXCLUDED_SECTIONS = {"related work", "related works", "references", "bibliography"}
_METHOD_SECTIONS = {"method", "methods", "methodology", "proposed method", "our approach"}
_CITATION = re.compile(r"\[\d+(?:\s*[,-]\s*\d+)*\]")
_AUTHOR_YEAR = re.compile(r"\([a-z][^();]{1,70},?\s+(?:19|20)\d{2}[a-z]?\b")
_COLUMN_FRAGMENT = re.compile(r"\b(?:nitude|tions|dens|prun|kens|mation) of\b")
_FIGURE_OR_TABLE = re.compile(r"^\s*(?:figure|fig\.|table)\s+[a-z]?\d+\b", re.I)
_NAMED_HEADING = re.compile(r"^\s*[A-Z][A-Z0-9-]{1,20}\s*:\s")
_DIAGRAM_TEXT = re.compile(r"<(?:img|txt)>|\b(?:figure|fig\.|table)\s+\d+\s*:", re.I)
_BASELINE_SENTENCE = re.compile(
    r"\b(?:we (?:compare|benchmark|integrate)|implementation with|often rely on|compared (?:with|to))\b",
)
_DASHES = str.maketrans({"\u00ad": None, "‐": "-", "‑": "-", "–": "-", "—": "-"})
_WORD_BREAK = re.compile(r"(?<=[a-z])-\s+(?=[a-z]{2,}\b)")

# Siblings are method mechanisms and can overlap. A stage category can coexist with a selector.
_RULES = tuple(
    (path, re.compile(pattern, re.I)) for path, pattern in (
        ((_VISUAL, "注意力与跨模态相关", "注意力排序"), r"attention (?:scores?|weights?|ranking|patterns?)|received attention|注意力(?:打分|排序|分数|权重)"),
        ((_VISUAL, "注意力与跨模态相关", "注意力头建模"), r"head[- ](?:adaptive|aware|importance|level)|importance of attention heads?|weighting heads|注意力头(?:权重|重要性|自适应)"),
        ((_VISUAL, "注意力与跨模态相关", "文本或查询引导"), r"(?:text|query|prompt)[- ](?:guided|aware|conditioned|relevance)|textual relevance|cross[- ]modal (?:alignment|residual|relevance)|text(?:ual)? guidance|text[- ]attention relevance|文本引导|查询引导|语义相关"),
        ((_VISUAL, "覆盖与代表性", "多样性与去重"), r"conditional diversity|diversity[- ]based|importance[- ]diversity|attention and diversity|orthogonal token|token duplication|duplication[- ]aware|residual[- ]space diversity|多样性|去重"),
        ((_VISUAL, "覆盖与代表性", "覆盖与锚点"), r"coverage(?:[- ](?:guided|oriented|maximization)| gain| criterion| and informativeness)|local coverage|salien\w*[- ]coverage|(?:spatial|relevance)[- ]anchors?|relevance[- ]anchored|k[- ]center|覆盖最大化|空间锚点|覆盖与"),
        ((_VISUAL, "覆盖与代表性", "迭代证据构建"), r"(?:dynamic )?iterative visual evidence construction|迭代视觉证据构建"),
        ((_VISUAL, "覆盖与代表性", "空间结构与位置"), r"spatial (?:integrity|sparsity|structure|anchors?|coordinates?)|visual co[- ]?\s*ordinates|positional bias(?: correction)?|position(?:al)?[- ]aware|空间(?:结构|坐标|稀疏性)|位置偏差"),
        ((_VISUAL, "信息保真与重建", "谱结构与熵"), r"(?:spectral(?: evolution| heat flow| structure)?|matrix entropy|entropy dynamics)[- ]?(?:guided)?|频谱|谱结构|矩阵熵"),
        ((_VISUAL, "信息保真与重建", "子空间与误差重建"), r"subspace reconstruction|approximation[- ]error|token parameterization|orthogonal token selection|residual energy|子空间重建|近似误差|参数化"),
        ((_VISUAL, "信息保真与重建", "合并与回收"), r"token (?:merging|recycling|condensation)|merg(?:es?|ing) (?:unselected |discarded |pruned )?(?:visual )?tokens?|aggregate and reconstruct tokens|token(?:合并|回收)|词元(?:合并|回收)"),
        ((_VISUAL, "信息流与分层调度", "信息流与跨层趋势"), r"information[- ]flow|token transition|token tendencies|token dynamics|cross[- ]modal dynamics|trend[- ]aware pruning|信息流|词元趋势|跨层趋势"),
        ((_VISUAL, "信息流与分层调度", "层位与分阶段压缩"), r"layer[- ]wise|after layer \d+|pyramid visual|stage[- ]wise|dual stage|hierarchical token selection|two[- ]stage (?:visual )?(?:token|pruning|selection)|multiple stages|分阶段(?:压缩|剪枝)|分层剪枝"),
        ((_VISUAL, "其他选择信号", "梯度灵敏度"), r"zeroth[- ]order gradient|gradient (?:estimation|sensitivity)|零阶梯度"),
        ((_VISUAL, "其他选择信号", "视觉分辨率"), r"dynamic visual token resolution|resolution adaptive|动态视觉分辨率"),
        ((_VISUAL, "其他选择信号", "图结构"), r"graph[- ]structured|graph[- ]based (?:visual )?(?:token|pruning)|图结构"),
        ((_ARCHITECTURE, "层剪枝"), r"pruning (?:redundant|transformer|decoder) layers|layer pruning|剪除(?:冗余|解码)层"),
        ((_ARCHITECTURE, "ViT Token 合并"), r"\btoken merging \(tome\)|\bmerg\w* tokens within (?:a |the )?vision transformer"),
    )
)


def _normalized(text: str) -> str:
    normalized = normalize_text(unicodedata.normalize("NFKC", text)).casefold().translate(_DASHES)
    return _WORD_BREAK.sub("", normalized)


def _owned_spans(quote: str, section: str | None, *, supplement: bool = False):
    """Use the clause where ownership is declared, before any explicit comparison."""
    if (section in _EXCLUDED_SECTIONS or _FIGURE_OR_TABLE.match(quote) or _NAMED_HEADING.match(quote)
            or _DIAGRAM_TEXT.search(quote)
            or (_CITATION.search(quote) and _COLUMN_FRAGMENT.search(quote.casefold()))):
        return
    for sentence in re.split(r"[。；;]|(?<=[.!?])\s+|[•●]", _normalized(quote)):
        if _BASELINE_SENTENCE.search(sentence):
            continue
        own = _OWN.search(sentence)
        if own:
            attributed = sentence[own.start():]
        elif ((section in _METHOD_SECTIONS or supplement) and re.search(r"[.!?]$", sentence) and not _OTHER.search(sentence)
              and not _CITATION.search(sentence) and not _AUTHOR_YEAR.search(sentence)):
            attributed = sentence
        else:
            continue
        yield _OTHER.split(attributed, maxsplit=1)[0]


def _card_matches(card: dict, passages: Sequence[Passage] = ()) -> list[dict]:
    descriptions: list[tuple[str, dict]] = []
    topic: list[tuple[str, dict]] = []
    for field in card.get("fields", []):
        kind = field.get("field")
        if kind not in _CLASSIFICATION_FIELDS or field.get("status") not in {"source_verified", "model_draft"}:
            continue
        for source in field.get("evidence", []):
            quote, page, pdf_path = source.get("quote"), source.get("page"), source.get("pdf_path")
            if not isinstance(quote, str) or not quote.strip() or not isinstance(page, int) or page < 1 or not pdf_path:
                continue
            evidence = {"field": kind, "quote": quote, "page": page, "pdf_path": pdf_path}
            section = source.get("section")
            if section in _EXCLUDED_SECTIONS:
                continue
            if kind == "problem" or section in _SCOPE_SECTIONS:
                topic.append((_normalized(quote), evidence))
            if kind in _RELEVANT_FIELDS:
                descriptions.extend((span, evidence) for span in _owned_spans(quote, section))

    if passages:
        first = passages[0]
        supplement = first.page == 1 and (first.section or "").startswith(("appendix", "supplementary material"))
        base = f"/api/v1/projects/{card['project_id']}/versions/{card['version_id']}/pdf"
        for passage in passages:
            evidence = {"field": "pdf", "quote": passage.text, "page": passage.page,
                        "pdf_path": f"{base}#page={passage.page}"}
            if passage.page <= 3 and (passage.section in _SCOPE_SECTIONS or supplement):
                topic.append((_normalized(passage.text), evidence))
            descriptions.extend((span, evidence) for span in _owned_spans(
                passage.text, passage.section,
                supplement=supplement and (passage.section or "").startswith(("appendix", "supplementary material")),
            ))

    owned_first = sorted(descriptions, key=lambda item: not _OWN.match(item[0]))
    hallucination = hallucination_matches(owned_first, topic=topic)
    if evidence := survey_evidence(descriptions):
        return hallucination or [{"path": [_STUDY, "综述"], "evidence": evidence}]
    if evidence := next((evidence for text, evidence in descriptions if _EMPIRICAL.search(text)), None):
        return [*hallucination, {"path": [_STUDY, "剪枝机制实证"], "evidence": evidence}]

    # Visual evidence selection can aid grounding without reducing the model's token budget.
    if hallucination:
        explicit = any(_VISUAL_SCOPE.search(text) and _EXPLICIT_COMPRESSION.search(text) and _EFFICIENCY.search(text)
                       for text, _ in descriptions)
        if explicit and all(match["path"][-1] == _COARSE for match in hallucination):
            hallucination = []
        elif not explicit:
            descriptions = []
    visual_context = any(_VISUAL_SCOPE.search(text) or _VISUAL_MODEL.search(text) for text, _ in (*descriptions, *topic))
    compression_evidence = next(
        (evidence for description, evidence in descriptions
         if _COMPRESSION.search(description) and (_VISUAL_SCOPE.search(description) or re.search(r"\btokens?\b|词元", description))),
        None,
    )
    matches = {}
    for path, pattern in _RULES:
        if path[0] == _VISUAL and not (visual_context and compression_evidence):
            continue
        for description, evidence in reversed(descriptions):
            if pattern.search(description) and not (
                path[-1] == "注意力排序" and re.search(r"\b(?:cls|text)\b.{0,30}\battention\b", description)
                and re.search(r"\([a-d]\)", description)
            ):
                matches[path] = {"path": list(path), "evidence": evidence}
                break
    if visual_context and compression_evidence and not matches:
        matches[(_VISUAL, _COARSE)] = {"path": [_VISUAL, _COARSE], "evidence": compression_evidence}
    return [*hallucination, *matches.values()]


def _method_analysis(card: dict) -> dict | None:
    for field in card.get("fields", []):
        if field.get("field") != "method" or field.get("status") != "model_draft":
            continue
        sources = [
            source for source in field.get("evidence", [])
            if source.get("pdf_path") and isinstance(source.get("page"), int) and source["page"] > 0
        ]
        if field.get("text") and sources:
            return {"text": field["text"], "sources": sources, "status": "model_draft"}
    return None


def build_method_inventory(
    cards: list[dict], *, scope: list[dict] | None = None,
    read_passages: Callable[[str], list[Passage]] | None = None,
) -> dict:
    """Return one auditable row per paper card and deduplicated counts at every taxonomy level."""
    papers = []
    members = defaultdict(list)
    unclassified = []
    coarse = []
    seen = set()
    for card in cards:
        card_id = card["id"]
        if card_id in seen:
            continue
        seen.add(card_id)
        matches = _card_matches(card)
        if read_passages is not None and all(match["path"][-1] in _REREAD_ROUTES for match in matches):
            matches = _card_matches(card, read_passages(card["version_id"]))
        papers.append({
            "card_id": card_id, "version_id": card["version_id"], "title": card["title"], "matches": matches,
            "analysis": _method_analysis(card),
        })
        if not matches:
            unclassified.append(card_id)
        if matches and all(match["path"][-1] == _COARSE for match in matches):
            coarse.append(card_id)
        for path in {
            tuple(match["path"][:depth])
            for match in matches for depth in range(1, len(match["path"]) + 1)
        }:
            members[path].append(card_id)
    versions_read = {paper["version_id"] for paper in papers}
    missing = [paper for paper in scope or [] if paper["version_id"] not in versions_read]
    return {
        "scope_total": len(scope) if scope is not None else len(papers),
        "cards_total": len(papers),
        "classified_count": len(papers) - len(unclassified),
        "mechanism_count": len(papers) - len(unclassified) - len(coarse),
        "coarse_count": len(coarse),
        "unclassified_count": len(unclassified),
        "labels": [
            {"path": list(path), "count": len(card_ids), "card_ids": card_ids}
            for path, card_ids in sorted(members.items())
        ],
        "papers": papers,
        "unclassified_ids": unclassified,
        "coarse_ids": coarse,
        "missing": missing,
    }
