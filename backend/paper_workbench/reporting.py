from __future__ import annotations

import hashlib
import itertools
import re

from .contracts import CLAIM_GUIDE, FIELD_GUIDES, PAPER_GUIDES, FieldId, Observation, ReviewRequest, normalize_text
from .library_store import LibraryStore


def verified_cell(project_id: str, version_id: str, observation: Observation, visible: list[str]) -> dict:
    if not any(observation.quote in normalize_text(text) for text in visible):
        raise ValueError("The quote must match text from the requested PDF page.")
    value = observation.value
    expression = re.escape(value)
    if re.match(r"[a-z0-9]", value, flags=re.I):
        expression = r"(?<![a-z0-9])" + expression
    if value[0].isdigit():
        expression = r"(?<!\d[.,])" + expression
    if re.search(r"[a-z0-9]$", value, flags=re.I):
        expression += r"(?![a-z0-9])"
    if value[-1].isdigit():
        expression += r"(?![.,]\d|\s*[%‰])"
    if not re.search(expression, observation.quote, flags=re.I):
        raise ValueError("Copy the field value directly from the quote.")
    if observation.budget_kind and observation.field_id != "budget":
        raise ValueError("Budget interpretation belongs to the budget field.")
    if observation.latency_scope and observation.field_id != "latency_scope":
        raise ValueError("Latency scope interpretation belongs to the latency scope field.")
    quote_id = hashlib.sha256(observation.quote.encode()).hexdigest()[:16]
    evidence = {
        "id": f"{version_id}:{observation.page}:{quote_id}",
        "version_id": version_id, "page": observation.page, "quote": observation.quote,
        "pdf_path": f"/api/v1/projects/{project_id}/versions/{version_id}/pdf#page={observation.page}",
    }
    return {
        "status": "located", "value": observation.value, "evidence": evidence,
        "budget_kind": observation.budget_kind, "latency_scope": observation.latency_scope,
    }


def missing_cell(reason: str) -> dict:
    return {"status": "missing", "reason": reason}


def retain_narrative_evidence(narrative: dict, valid_ids: set[str]) -> tuple[dict, list[dict], int]:
    sections = []
    excluded = []
    checked = 0
    for section in narrative["sections"]:
        paragraphs = []
        for index, paragraph in enumerate(section["paragraphs"]):
            checked += 1
            ids = paragraph["evidence_ids"]
            if ids and valid_ids.issuperset(ids):
                paragraphs.append(paragraph)
            else:
                excluded.append({"code": "narrative_dangling_citation", "section": section["kind"], "item_index": index})
        if paragraphs:
            sections.append({**section, "paragraphs": paragraphs})
    status = narrative["status"]
    if not sections and excluded:
        status = "unavailable"
    elif len(sections) < len(narrative["sections"]):
        status = "partial"
    return {**narrative, "status": status, "sections": sections}, excluded, checked


COMPARISON_FIELDS: dict[FieldId, tuple[FieldId, ...]] = {
    "budget": ("budget", "budget_denominator", "initial_tokens"),
    "accuracy": ("accuracy", "accuracy_metric", "benchmark", "backbone", "budget", "budget_denominator", "pruning_boundary"),
    "latency": ("latency", "latency_metric", "latency_scope", "hardware", "batch_size", "backbone",
                "attention_backend", "benchmark", "baseline"),
}


def compare(papers: list[dict], *, reviewed: bool = False, include_unreported: bool = True) -> list[dict]:
    if not papers or "budget" not in papers[0]["fields"]:
        return []
    findings = []
    for left, right in itertools.combinations(papers, 2):
        for metric, required in COMPARISON_FIELDS.items():
            left_fields = left["fields"]
            right_fields = right["fields"]
            if not include_unreported and not any(fields.get(metric, {}).get("evidence") for fields in (left_fields, right_fields)):
                continue
            evidence_ids = set()
            different = []
            missing = []
            for field_id in required:
                a, b = left_fields.get(field_id, {}), right_fields.get(field_id, {})
                evidence_ids.update(cell["evidence"]["id"] for cell in (a, b) if cell.get("evidence"))
                if not a.get("evidence") or not b.get("evidence"):
                    missing.append(f"missing:{field_id}")
                    continue
                interpretation = {"budget": "budget_kind", "latency_scope": "latency_scope"}.get(field_id)
                if interpretation:
                    if a.get(interpretation) and b.get(interpretation):
                        if a[interpretation] != b[interpretation]:
                            different.append(f"mismatch:{interpretation}")
                    else:
                        missing.append(f"missing:{interpretation}")
                if field_id not in {metric, "latency_scope"} and a["value"].casefold() != b["value"].casefold():
                    different.append(f"mismatch:{field_id}")
            blockers = different + missing
            if different:
                alignment = "different_conditions"
            elif missing or not reviewed:
                alignment = "insufficient_evidence"
                if not reviewed:
                    blockers.append("pending_review")
            else:
                alignment = "comparable"
            findings.append({
                "metric": metric, "left": left["version"]["id"], "right": right["version"]["id"],
                "alignment": alignment, "blockers": blockers, "evidence_ids": sorted(evidence_ids),
            })
    return findings


def review_report(library: LibraryStore, project_id: str, report: dict, review: ReviewRequest) -> dict:
    papers = {paper["version"]["id"]: paper for paper in report["papers"]}
    invalidated = set()
    for edit in review.edits:
        version_id = str(edit.version_id)
        if version_id not in papers:
            raise ValueError("A review can only edit a version frozen in this run.")
        if edit.field_id not in papers[version_id]["fields"]:
            raise ValueError("The field does not belong to this research workflow.")
        if edit.observation is None:
            cell = missing_cell("removed_by_review")
        else:
            if edit.observation.field_id != edit.field_id:
                raise ValueError("The observation field does not match the edited field.")
            original = library.read_pdf_page(project_id, version_id, edit.observation.page)["text"]
            cell = verified_cell(project_id, version_id, edit.observation, [original])
        previous = papers[version_id]["fields"][edit.field_id]
        if previous.get("evidence") and any(previous.get(key) != cell.get(key) for key in (
            "value", "evidence", "budget_kind", "latency_scope",
        )):
            invalidated.add(previous["evidence"]["id"])
        papers[version_id]["fields"][edit.field_id] = cell
    for paper in papers.values():
        for cell in paper["fields"].values():
            if cell["status"] == "located":
                cell["status"] = "confirmed"
    reviewed = {
        **report, "parent_revision": review.expected_revision, "review_note": review.note,
        "comparisons": compare(report["papers"], reviewed=True) if report.get("skill") == "vlm_token_pruning" else [],
    }
    if report.get("research") and review.edits:
        brief = report["research"]
        refreshed = []
        gaps = [
            gap for gap in brief["gaps"]
            if not gap.startswith(("未定位证据：", "缺少可用证据："))
            and not re.match(r"^\d+ / \d+ 批未形成通过审计的模型归纳", gap)
        ]
        for section in brief["sections"]:
            items = [item for item in section["items"] if invalidated.isdisjoint(item["evidence_ids"])]
            if "evidence_coverage" in brief and section["kind"] in {"consensus", "differences"}:
                versions_by_label: dict[str, set[str]] = {}
                for item in items:
                    versions_by_label.setdefault(item["label"], set()).update(
                        source_id.split(":", 1)[0] for source_id in item["evidence_ids"]
                    )
                items = [item for item in items if len(versions_by_label[item["label"]]) >= 2]
            refreshed.append({**section, "items": items})
            if not items:
                gaps.append(f"缺少可用证据：{section['title']}")
        missing_papers = [paper["version"]["title"] for paper in papers.values()
                          if not any(cell.get("evidence") for cell in paper["fields"].values())]
        gaps.extend(f"未定位证据：{title}" for title in missing_papers)
        touched = sum(len(section["items"]) for section in brief["sections"]) - sum(len(section["items"]) for section in refreshed)
        if touched:
            gaps.append(f"人工修改原文证据后，已移除 {touched} 条使用旧证据的综合结论。")
        reviewed["research"] = {
            **brief, "sections": refreshed, "gaps": gaps,
            "coverage": {"total": len(papers), "with_evidence": len(papers) - len(missing_papers)},
        }
        if narrative := brief.get("narrative"):
            valid_ids = {
                evidence["id"] for paper in papers.values() for cell in paper["fields"].values()
                if (evidence := cell.get("evidence"))
            } - invalidated
            refreshed_narrative, excluded, _ = retain_narrative_evidence(narrative, valid_ids)
            reviewed["research"]["narrative"] = refreshed_narrative
            if excluded:
                gaps.append(f"人工修改原文证据后，已移除 {len(excluded)} 段引用旧证据的正文。")
        if "evidence_coverage" in brief:
            from .harness.research_workflow import evidence_coverage, survey_synthesis

            reviewed["research"]["evidence_coverage"] = evidence_coverage(list(papers.values()), refreshed)
            if "synthesis_batches" in brief:
                reviewed["research"].update(survey_synthesis(list(papers.values()), refreshed))
    if report.get("research") and "comparison_checks" in report["research"]:
        reviewed["research"] = {**reviewed["research"],
                                "comparison_checks": compare(list(papers.values()), reviewed=True, include_unreported=False)}
    return reviewed


def review_feedback(draft: dict, confirmed: dict) -> dict:
    before_by_version = {paper["version"]["id"]: paper["fields"] for paper in draft["papers"]}
    changes = []
    versions = []
    for paper in confirmed["papers"]:
        version = paper["version"]
        version_id = version["id"]
        versions.append({key: version[key] for key in ("id", "sha256", "title")})
        for field_id, after in paper["fields"].items():
            before = before_by_version[version_id][field_id]
            content_keys = ("value", "evidence", "budget_kind", "latency_scope")
            if all(before.get(key) == after.get(key) for key in content_keys):
                continue
            if "evidence" not in before:
                operation = "added"
            elif "evidence" not in after:
                operation = "removed"
            else:
                operation = "corrected"
            changes.append({
                "version_id": version_id, "field_id": field_id, "operation": operation,
                "before": before, "after": after,
            })
    return {
        "project_id": confirmed["project_id"], "run_id": confirmed["run_id"],
        "revision": confirmed["revision"], "parent_revision": draft["revision"],
        "question": confirmed["question"], "model_label": confirmed["model_label"],
        "retrieval": confirmed["retrieval"], "versions": versions,
        "review_note": confirmed.get("review_note", ""), "changes": changes,
    }


def render_markdown(report: dict, *, api_base: str = "") -> str:
    def plain(text: str) -> str:
        text = normalize_text(text)
        return re.sub(r"([\\`*_{}\[\]()<>#+.!|])", r"\\\1", text)

    lines = ["# 科研证据与复现报告", "", plain(report["question"]), "",
             f'修订 {report["revision"]} · {plain(report["model_label"])}', ""]
    if report.get("review_state") == "draft":
        lines[2:2] = ["> 草稿 · 待人工复核", ""]
    if follow_up := report.get("follow_up"):
        lines += [f'本轮补查 · {plain(follow_up["note"])}', ""]
    if brief := report.get("research"):
        by_id = {
            evidence["id"]: (paper["version"]["title"], evidence)
            for paper in report["papers"] for cell in paper["fields"].values() if (evidence := cell.get("evidence"))
        }
        scope = brief["coverage"]
        narrative = brief.get("narrative")
        if narrative:
            if narrative["status"] == "partial":
                lines += ["> 综述正文仅完成部分章节。", ""]
            elif narrative["status"] in {"unavailable", "offline"}:
                lines += ["> 本次未生成模型正文，可以查看证据附录。", ""]
            for section in narrative["sections"]:
                lines += [f'## {plain(section["title"])}', ""]
                for paragraph in section["paragraphs"]:
                    links = []
                    for source_id in paragraph["evidence_ids"]:
                        if match := by_id.get(source_id):
                            _title, evidence = match
                            links.append(f'[PDF 第 {evidence["page"]} 页]({api_base}{evidence["pdf_path"]})')
                    lines += [plain(paragraph["text"]) + (f'　{" · ".join(links)}' if links else ""), ""]
        lines += ["## 证据附录", "", f'获得原文证据的论文 {scope["with_evidence"]} / {scope["total"]}', ""]
        if not narrative and (batches := brief.get("synthesis_batches")):
            lines += [f'形成模型综合的批次 {batches["with_synthesis"]} / {batches["total"]}', ""]
        for section in brief["sections"]:
            lines += [f'### {plain(section["title"])}', ""]
            for item in section["items"]:
                references = []
                for evidence_id in item["evidence_ids"]:
                    if match := by_id.get(evidence_id):
                        title, evidence = match
                        references.append(f'[{plain(title)} · PDF 第 {evidence["page"]} 页]({api_base}{evidence["pdf_path"]})')
                text = plain(item["text"])
                prefix = f'**{plain(item["label"])}**　' if item.get("label") else ""
                lines.append(f'- {prefix}{text}' + (f'　{" · ".join(references)}' if references else ""))
            lines.append("")
        if brief["gaps"]:
            lines += ["### 待补证据", "", *(f"- {plain(gap)}" for gap in brief["gaps"]), ""]
    for index, paper in enumerate(report["papers"], 1):
        version = paper["version"]
        lines += [f'## {index}. {plain(version["title"])}', "", f'PDF SHA-256 `{version["sha256"]}`', ""]
        for field_id, cell in paper["fields"].items():
            label = (FIELD_GUIDES | PAPER_GUIDES | CLAIM_GUIDE)[field_id][0]
            if evidence := cell.get("evidence"):
                reference = f'[PDF 第 {evidence["page"]} 页]({api_base}{evidence["pdf_path"]})'
                qualifier = cell["budget_kind"] or cell["latency_scope"]
                value = plain(cell["value"]) + (f" · {plain(qualifier)}" if qualifier else "")
                lines += [f'- **{label}**　{value}。{reference}', f'  > {plain(evidence["quote"])}']
            else:
                lines += [f'- **{label}**　缺少证据（{plain(cell["reason"])}）']
        lines.append("")
    comparisons = report.get("research", {}).get("comparison_checks", report["comparisons"])
    if comparisons:
        lines += ["## 可比性", ""]
    paper_index = {paper["version"]["id"]: index for index, paper in enumerate(report["papers"], 1)}
    for comparison in comparisons:
        blockers = "、".join(plain(item) for item in comparison["blockers"])
        lines.append(
            f'- 论文 {paper_index[comparison["left"]]} 与 {paper_index[comparison["right"]]} · '
            f'{FIELD_GUIDES[comparison["metric"]][0]} · {plain(comparison["alignment"])}'
            + (f"（{blockers}）" if blockers else "")
        )
    if report.get("review_note"):
        lines += ["", "## 复核笔记", "", plain(report["review_note"])]
    lines += ["", "PDF 链接可在运行本工作台的 API 上打开。", ""]
    return "\n".join(lines)
