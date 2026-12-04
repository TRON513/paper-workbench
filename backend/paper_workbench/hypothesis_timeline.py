"""Project persisted research artifacts into the user-visible execution timeline."""
from __future__ import annotations

import re

from .bibliography import normalized_arxiv

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_LOCAL_PDF = re.compile(rf"/api/v1/projects/{_UUID}/versions/{_UUID}/pdf#page=([1-9]\d*)")
_ARXIV_SOURCE = re.compile(r"https://arxiv\.org/(abs|pdf)/([a-zA-Z0-9./-]+)(?:#page=([1-9]\d*))?")
_ROUND_STAGE = re.compile(r"H[1-9]\d*:round-[1-9]\d*:(lookup-\d+|critic|experiment-review|author|judge|decision)")
_PUBLIC_LOOKUP = re.compile(r"public:(recent|cross_domain|followup):[1-9]\d*")
_DECISIONS = {
    "ready_to_test": "待实验",
    "covered": "已有工作覆盖",
    "refuted": "已反驳",
    "unresolved": "尚有争议",
}
_PRIVATE_MARKUP = re.compile(
    r"<(think|thinking|analysis|reasoning)(?:\s[^>]*)?>[\s\S]*?(?:</\1\s*>|\Z)",
    flags=re.IGNORECASE,
)


def _text(value: object, limit: int = 400) -> str:
    if isinstance(value, str):
        return " ".join(_PRIVATE_MARKUP.sub("", value).split())[:limit]
    return ""


def _objects(value: object, limit: int = 8) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value[:limit] if isinstance(item, dict)]


def _strings(value: object, limit: int = 6) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(text for item in value[:limit] if (text := _text(item, 180))))


def _attach(details: list[str], label: str, value: object) -> None:
    if text := _text(value):
        details.append(f"{label} · {text}")


def _sources(hits: list[dict], *, public: bool) -> list[dict]:
    sources = {}
    for item in hits:
        source_id, title = _text(item.get("id"), 120), _text(item.get("title"), 260)
        if not source_id or not title:
            continue
        page = item.get("page")
        if type(page) is not int or page < 1:
            page = None
        if public:
            url = _text(item.get("source_url"), 500)
            match = _ARXIV_SOURCE.fullmatch(url)
            if not match or not normalized_arxiv(match[2]):
                continue
            path_kind, page_fragment = match[1], match[3]
            if path_kind == "pdf" and (not page or page_fragment != str(page)):
                continue
            if path_kind == "abs" and (page or page_fragment):
                continue
            link = {"source_kind": "public", "source_url": url}
        else:
            pdf_path = _text(item.get("pdf_path"), 500)
            match = _LOCAL_PDF.fullmatch(pdf_path)
            if not page or not match or match[1] != str(page):
                continue
            link = {"pdf_path": pdf_path}
        sources.setdefault(source_id, {
            "id": source_id,
            "title": title,
            **link,
            **({"page": page} if page else {}),
        })
        if len(sources) >= 4:
            break
    return list(sources.values())


def _lookup(data: object, *, public: bool) -> dict:
    payload = data if isinstance(data, dict) else {}
    hits = _objects(payload.get("hits") if payload else data)
    result = {
        "summary": "公开索引暂不可用。" if public and payload.get("available") is False
        else f"找到 {len(hits)} 条可回查来源。" if hits else "这次检索没有命中来源。",
    }
    if query := _text(payload.get("query"), 180):
        result["details"] = [f"检索词 · {query}"]
    if sources := _sources(hits, public=public):
        result["sources"] = sources
    return result


def _adjudication(payload: dict, *, final: bool) -> dict:
    proposed = payload.get("status")
    status = _DECISIONS.get(proposed) if isinstance(proposed, str) else None
    label = "本轮判定" if final else "裁判建议"
    details = []
    _attach(details, "依据", payload.get("summary"))
    _attach(details, "待查问题", payload.get("followup_check"))
    _attach(details, "候选检索词", payload.get("followup_query"))
    if not final:
        for item in _objects(payload.get("resolutions"), 2):
            _attach(details, "异议处理建议", item.get("resolution"))
    return {"summary": f"{label} · {status}" if status else f"{label}尚未形成。", "details": details}


def summarize_phase(phase: str, data: object) -> dict:
    """Return only bounded display fields from a known stage artifact."""
    payload = data if isinstance(data, dict) else {}
    if phase == "corpus" and isinstance(data, list):
        evidenced = sum(isinstance(item, dict) and bool(item.get("evidence")) for item in data)
        return {"summary": f"已整理 {len(data)} 篇锁定论文，其中 {evidenced} 篇有可回查证据。"}
    if phase in {"proposal:theory", "proposal:empirical"}:
        details = []
        for card in _objects(payload.get("cards"), 5):
            title, hypothesis = _text(card.get("title"), 160), _text(card.get("hypothesis"), 240)
            if title and hypothesis:
                details.append(f"{title} · {hypothesis}")
        return {
            "summary": f"形成 {len(details)} 个候选假设。" if details else "本次提案未形成完整的候选假设。",
            "details": details,
        }
    if phase == "critic:opening-search-plan":
        details = []
        for item in _objects(payload.get("checks"), 3):
            card_id = _text(item.get("id"), 10)
            queries = _strings(item.get("queries"), 2)
            if re.fullmatch(r"H[1-9]\d*", card_id) and queries:
                details.append(f"{card_id} · {' / '.join(queries)}")
        return {"summary": "反方已为候选安排近邻工作和反例检索。" if details else "尚无可用的检索计划。",
                "details": details}
    if phase in {"public:plan", "public:refine"}:
        lane_labels = {"recent": "近期相关", "cross_domain": "跨领域", "followup": "待选补查"}
        details = [
            f"{label} · {query}"
            for lane, label in lane_labels.items()
            for query in _strings(payload.get(lane), 3)
        ]
        return {"summary": "公开文献检索计划已生成。" if details else "公开检索规划未返回可用检索词。",
                "details": details[:8]}
    if _PUBLIC_LOOKUP.fullmatch(phase):
        return _lookup(data, public=True)
    if phase == "brief":
        return {"summary": "简报草案已生成，待核对引用。" if _text(payload.get("brief")) else "简报撰写未返回可用正文。"}
    if phase == "verify":
        return {"summary": "引用的论文版本和原页已核验。"}
    match = _ROUND_STAGE.fullmatch(phase)
    if not match:
        return {}
    stage = match[1]
    if stage.startswith("lookup-"):
        return _lookup(data, public=False)
    if stage in {"judge", "decision"}:
        return _adjudication(payload, final=stage == "decision")
    if stage == "author":
        details = []
        _attach(details, "修订", payload.get("revision"))
        card = payload.get("card")
        if isinstance(card, dict):
            _attach(details, "修订后假设", card.get("hypothesis"))
            _attach(details, "验证实验", card.get("experiment"))
        return {"summary": "作者提交了修订建议。" if details else "本轮未返回可展示的修订。",
                "details": details}
    assessment = _text(payload.get("assessment"))
    details = []
    _attach(details, "审阅摘要", assessment)
    if stage == "experiment-review":
        return {"summary": "实验评审已检查对照与可执行性。" if assessment else "实验评审未返回可用结论。",
                "details": details}
    objections = [item for item in _objects(payload.get("objections"), 2) if _text(item.get("claim"))]
    for item in objections:
        _attach(details, "关键异议", item.get("claim"))
        _attach(details, "可查证问题", item.get("check"))
    if not isinstance(payload.get("objections"), list):
        summary = "反方未返回可用的异议列表。"
    else:
        summary = f"反方提出 {len(objections)} 项关键异议。" if objections else "反方未提出实质异议。"
    return {"summary": summary, "details": details}
