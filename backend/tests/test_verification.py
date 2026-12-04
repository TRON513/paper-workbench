from copy import deepcopy

import pytest

from paper_workbench.contracts import Observation
from paper_workbench.library_store import LibraryStore
from paper_workbench.reporting import verified_cell
from paper_workbench.verification import VerificationUnavailable, verify_report
from test_workbench import make_pdf


FIRST = "We rank paper citations using sparse graph retrieval."
SECOND = "We rank previously retrieved text using dense attention."


def _import(library, project, name, method, hardware):
    setup = f"We ran the experiment on NVIDIA {hardware}."
    version, _ = library.import_pdf(project, name, make_pdf([method, setup]), None, None)
    return {"version": version, "fields": {
        "method": verified_cell(project, version["id"], Observation(field_id="method", page=1, value=method, quote=method), [method]),
        "hardware": verified_cell(project, version["id"], Observation(field_id="hardware", page=1, value=hardware, quote=setup), [setup]),
    }}


def _report(library, project):
    left = _import(library, project, "graph.pdf", FIRST, "A40")
    right = _import(library, project, "dense.pdf", SECOND, "A100")
    claims = [
        {"text": f"{left['version']['title']} · 使用稀疏图对论文引文排序。",
         "label": "排序方法", "origin": "synthesis", "evidence_ids": [left["fields"]["method"]["evidence"]["id"]]},
        {"text": f"{right['version']['title']} · 通过注意力对已检索文本排序。",
         "label": "排序方法", "origin": "synthesis", "evidence_ids": [right["fields"]["method"]["evidence"]["id"]]},
    ]
    return {"skill": "paper_discussion", "papers": [left, right], "research": {
        "kind": "paper_discussion", "gaps": [], "sections": [{"kind": "differences", "title": "分歧与可比性", "items": claims}],
    }}


def _version_ids(report):
    return [paper["version"]["id"] for paper in report["papers"]]


def test_reopens_pdf_and_pages_without_mutating_report(tmp_path, monkeypatch):
    library = LibraryStore(tmp_path)
    project = library.create_project("Evidence checking")["id"]
    report = _report(library, project)
    original = deepcopy(report)
    reads = []
    get_page = library.read_pdf_page

    def record(*args):
        reads.append(args)
        return get_page(*args)

    monkeypatch.setattr(library, "read_pdf_page", record)
    verified = verify_report(library, project, report, version_ids=_version_ids(report))
    assert verified["verification"] == {
        "status": "passed", "pdfs_checked": 2, "pages_checked": 2, "fields_checked": 4, "fields_rejected": 0,
        "claims_checked": 2, "claims_rejected": 0, "semantic_review_required": True, "issues": [],
    }
    assert len(reads) == 2
    assert verified["research"]["evidence_coverage"]["synthesized"] == 2
    assert report == original


def test_drops_forged_fields_and_incomplete_or_misattributed_claims(tmp_path):
    library = LibraryStore(tmp_path)
    project = library.create_project("Evidence checking")["id"]
    report = _report(library, project)
    left, right = report["papers"]
    left["fields"]["method"]["value"] = SECOND
    left["fields"]["hardware"]["evidence"]["pdf_path"] = "/api/wrong-project"
    right["fields"]["resources"] = deepcopy(right["fields"]["method"])
    right["fields"]["resources"]["evidence"]["version_id"] = left["version"]["id"]
    items = report["research"]["sections"][0]["items"]
    items.append({**items[1], "text": items[0]["text"]})
    verified = verify_report(library, project, report, version_ids=_version_ids(report))
    assert verified["research"]["sections"][0]["items"] == []
    assert verified["research"]["evidence_coverage"]["represented"] == 0
    assert verified["research"]["coverage"] == {"total": 2, "with_evidence": 1}
    assert verified["verification"]["status"] == "partial"
    assert verified["verification"]["fields_rejected"] == 3
    assert verified["verification"]["claims_rejected"] == 3
    assert verified["verification"]["semantic_review_required"] is False
    assert {issue["code"] for issue in verified["verification"]["issues"]} == {
        "field_proof_mismatch", "field_wrong_source", "claim_dangling_citation", "claim_source_mismatch", "claim_group_incomplete",
    }


def test_uses_frozen_scope_and_rejects_mutated_pdf_bytes(tmp_path):
    library = LibraryStore(tmp_path)
    project = library.create_project("Evidence checking")["id"]
    report = _report(library, project)
    ids = _version_ids(report)
    with pytest.raises(VerificationUnavailable, match="frozen_version_scope_mismatch"):
        verify_report(library, project, report, version_ids=ids[::-1])
    unrelated = library.create_project("Separate project")["id"]
    with pytest.raises(VerificationUnavailable, match="frozen_version_lookup_failed"):
        verify_report(library, unrelated, report, version_ids=ids)
    archived_path = library.pdf(project, ids[0])
    archived_path.write_bytes(archived_path.read_bytes() + b"modified")
    with pytest.raises(VerificationUnavailable, match="frozen_pdf_digest_mismatch"):
        verify_report(library, project, report, version_ids=ids)
