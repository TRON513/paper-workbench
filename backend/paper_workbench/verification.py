from __future__ import annotations

import hashlib
import sqlite3
from collections import defaultdict
from copy import deepcopy

from pydantic import ValidationError

from .contracts import Observation, guides_for, normalize_text
from .library_store import LibraryStore
from .reporting import compare, missing_cell, retain_narrative_evidence, verified_cell
from .harness.research_workflow import evidence_coverage, survey_synthesis
from .research_skills import RESEARCH_SKILLS


class VerificationUnavailable(RuntimeError):
    """A frozen source or report manifest could not be verified."""


def verify_report(library: LibraryStore, project_id: str, report: dict, *, version_ids: list[str] | tuple[str, ...]) -> dict:
    """Check a draft against archived PDF bytes and the ingested page text."""
    draft = deepcopy(report)
    expected_versions = [str(version_id) for version_id in version_ids]
    papers = draft["papers"]
    actual_versions = [str(paper["version"]["id"]) for paper in papers]
    if actual_versions != expected_versions or len(set(expected_versions)) != len(expected_versions):
        raise VerificationUnavailable("frozen_version_scope_mismatch")

    guides = guides_for(draft["skill"])
    issues: list[dict] = []
    fields_checked = 0
    source_files: set[str] = set()
    pages: dict[tuple[str, int], str] = {}
    sources: dict[str, dict] = {}

    def page_text(version: dict, page: int) -> str:
        version_id, sha256 = version["id"], version["sha256"]
        try:
            if sha256 not in source_files:
                with library.pdf(project_id, version_id).open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
                        raise VerificationUnavailable("frozen_pdf_digest_mismatch")
                source_files.add(sha256)
            key = (version_id, page)
            if key not in pages:
                row = library.read_pdf_page(project_id, version_id, page)
                if row["version_id"] != version_id or row["page_index"] != page or not isinstance(row["text"], str):
                    raise VerificationUnavailable("frozen_pdf_page_invalid")
                pages[key] = row["text"]
            return pages[key]
        except (LookupError, OSError, sqlite3.Error) as error:
            raise VerificationUnavailable("frozen_pdf_read_failed") from error

    for paper in papers:
        version = paper["version"]
        version_id = str(version["id"])
        try:
            canonical = library.version(project_id, version_id)
        except (LookupError, OSError, sqlite3.Error) as error:
            raise VerificationUnavailable("frozen_version_lookup_failed") from error
        if any(version.get(key) != canonical.get(key) for key in ("id", "paper_id", "sha256", "page_count")):
            raise VerificationUnavailable("frozen_version_manifest_mismatch")
        paper["version"] = canonical
        fields = paper["fields"]
        for field_id, cell in list(fields.items()):
            if (field_id in guides and isinstance(cell, dict) and cell.get("status") == "missing"
                    and set(cell) <= {"status", "reason"}):
                continue
            fields_checked += 1
            code, verified = _verify_field(project_id, canonical, field_id, cell, guides, page_text)
            if code:
                issues.append({"code": code, "version_id": version_id, "field_id": field_id})
                if field_id in guides:
                    fields[field_id] = missing_cell(code)
                else:
                    del fields[field_id]
                continue
            assert verified is not None
            fields[field_id] = verified
            evidence = verified["evidence"]
            source = sources.setdefault(evidence["id"], {**evidence, "title": canonical["title"], "fields": set()})
            source["fields"].add(field_id)

    fields_rejected = len(issues)
    claims_checked = _verify_research(draft, sources, issues)
    research = draft.get("research", {})
    semantic_review = bool(research.get("narrative", {}).get("sections")) or any(
        item.get("origin") == "synthesis" for section in research.get("sections", []) for item in section["items"]
    )
    draft["comparisons"] = compare(papers) if draft["skill"] == "vlm_token_pruning" else []
    draft["verification"] = {
        "status": "partial" if issues else "passed",
        "fields_checked": fields_checked,
        "fields_rejected": fields_rejected,
        "claims_checked": claims_checked,
        "claims_rejected": len(issues) - fields_rejected,
        "issues": issues,
        "semantic_review_required": semantic_review,
        "pdfs_checked": len(source_files),
        "pages_checked": len(pages),
    }
    return draft


def _verify_field(project_id, version, field_id, cell, guides, page_text) -> tuple[str | None, dict | None]:
    if field_id not in guides or not isinstance(cell, dict) or cell.get("status") not in ("located", "confirmed"):
        return "field_malformed", None
    evidence = cell.get("evidence")
    if not isinstance(evidence, dict):
        return "field_malformed", None
    page = evidence.get("page")
    if evidence.get("version_id") != version["id"] or type(page) is not int or not 1 <= page <= version["page_count"]:
        return "field_wrong_source", None
    try:
        observation = Observation(field_id=field_id, value=cell.get("value"), page=page, quote=evidence.get("quote"),
                                  budget_kind=cell.get("budget_kind"), latency_scope=cell.get("latency_scope"))
    except ValidationError:
        return "field_malformed", None
    original = page_text(version, page)
    try:
        checked = verified_cell(project_id, version["id"], observation, [original])
    except ValueError:
        return "field_proof_mismatch", None
    if any(evidence.get(key) != value for key, value in checked["evidence"].items()):
        return "field_proof_mismatch", None
    return None, {**checked, "status": cell["status"]}


def _verify_research(draft: dict, sources: dict, issues: list[dict]) -> int:
    research = draft.get("research")
    if research is None:
        return 0
    skill = RESEARCH_SKILLS.get(draft["skill"])
    if skill is None or research.get("kind") != draft["skill"]:
        raise VerificationUnavailable("research_skill_manifest_mismatch")

    counts = 0
    sections = []
    rules = {section.kind: section for section in skill.sections}
    gaps = [gap for gap in research["gaps"] if not gap.startswith(("未定位证据：", "缺少可用证据："))]
    for section in research["sections"]:
        name = section["kind"]
        rule = rules.get(name)
        items = []
        versions_by_label: dict[str, set[str]] = defaultdict(set)
        for index, item in enumerate(section["items"]):
            counts += 1
            code = _claim_issue(item, rule, sources)
            if code:
                issues.append({"code": code, "section": name, "item_index": index})
                continue
            source = sources[item["evidence_ids"][0]]
            versions_by_label[item.get("label", "")].add(source["version_id"])
            items.append((index, item))
        if rule is None:
            continue
        verified_items = []
        for index, item in items:
            if len(versions_by_label[item.get("label", "")]) < rule.minimum_papers:
                issues.append({"code": "claim_group_incomplete", "section": name, "item_index": index})
            else:
                verified_items.append(item)
        if not verified_items and len(draft["papers"]) >= rule.minimum_papers:
            gaps.append(f"缺少可用证据：{rule.title}")
        sections.append({"kind": name, "title": rule.title, "items": verified_items})

    papers = draft["papers"]
    missing = [paper["version"]["title"] for paper in papers if not any(cell.get("evidence") for cell in paper["fields"].values())]
    gaps.extend(f"未定位证据：{title}" for title in missing)
    research.update(sections=sections, gaps=gaps, coverage={"total": len(papers), "with_evidence": len(papers) - len(missing)},
                    evidence_coverage=evidence_coverage(papers, sections))
    if "synthesis_batches" in research:
        research.update(survey_synthesis(papers, sections))
    if narrative := research.get("narrative"):
        filtered, excluded, checked = retain_narrative_evidence(narrative, set(sources))
        research["narrative"] = filtered
        issues.extend(excluded)
        counts += checked
    if draft["skill"] == "paper_discussion":
        research["comparison_checks"] = compare(papers, include_unreported=False)
    return counts


def _claim_issue(item, rule, sources) -> str | None:
    if rule is None or not isinstance(item, dict):
        return "claim_malformed"
    ids = item.get("evidence_ids")
    text, label, origin = item.get("text"), item.get("label", ""), item.get("origin")
    if (not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str)
            or not isinstance(text, str) or not text.strip() or not isinstance(label, str)
            or origin not in ("extractive", "synthesis") or (rule.minimum_papers > 1 and not label.strip())):
        return "claim_malformed"
    source = sources.get(ids[0])
    if source is None:
        return "claim_dangling_citation"
    if not source["fields"].intersection(rule.fields):
        return "claim_source_mismatch"
    prefix = f"{source['title']} · "
    if not text.startswith(prefix):
        return "claim_source_mismatch"
    claim = normalize_text(text[len(prefix):])
    if not claim or (origin == "extractive" and (len(claim) < 12 or claim not in source["quote"])):
        return "claim_source_mismatch"
    return None
