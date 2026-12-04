from __future__ import annotations

import pytest

from paper_workbench.hypothesis_evidence import build_paper_packets, lookup_evidence
from paper_workbench.library_store import LibraryStore
from test_workbench import make_pdf

METHOD = "We introduce a new way to retain paired evidence tokens for spatial reasoning."
SECOND_PAGE = "This appendix studies contrastive swaps that preserve the original sparsity ratio."
FOREIGN = "This page contains a foreign set of contrastive swaps."


def add_paper(library: LibraryStore, project: str, title: str, *pages: str) -> dict:
    version, _ = library.import_pdf(project, f"{title}.pdf", make_pdf(*([line] for line in pages)), None, None)
    return {**version, "version_id": version["id"]}


def test_hypothesis_packets_keep_scope_and_require_matching_pdf_proofs(tmp_path):
    library = LibraryStore(tmp_path)
    project = library.create_project("test corpus")["id"]
    selected = add_paper(library, project, "Paired retention", METHOD)
    uncataloged = add_paper(library, project, "Contrastive swaps", SECOND_PAGE)
    selected["card_id"] = "pinned-revision"
    selected["card"] = {
        "version_id": selected["version_id"],
        "fields": [
            {"field": "limitations", "status": "model_draft", "text": "A corrupt draft.",
             "evidence": [{"page": 1, "quote": "This only appeared in an imagined paper."}]},
            {"field": "method", "status": "model_draft", "text": "Paired visual evidence retention.",
             "evidence": [{"page": 1, "quote": METHOD}]},
        ],
    }
    packets = build_paper_packets(library, project, [selected, uncataloged])
    assert [packet["version_id"] for packet in packets] == [selected["version_id"], uncataloged["version_id"]]
    assert packets[0]["card_id"] == "pinned-revision"
    assert packets[0]["field_status"] == {"method": "model_draft"}
    assert packets[0]["evidence"][0]["quote"] == METHOD
    assert packets[0]["evidence"][0]["pdf_path"].endswith(f"/{selected['version_id']}/pdf#page=1")
    assert packets[1]["text_pages"] == 1
    assert packets[1]["card_id"] is None
    assert packets[1]["evidence"][0]["quote"] == SECOND_PAGE


def test_hypothesis_lookup_reads_original_pages_inside_frozen_versions(tmp_path):
    library = LibraryStore(tmp_path)
    project = library.create_project("test corpus")["id"]
    other = library.create_project("another library")["id"]
    selected = add_paper(library, project, "Pruning methods", METHOD, SECOND_PAGE)
    foreign = add_paper(library, other, "Contrastive swaps", FOREIGN)
    hit, = lookup_evidence(library, project, [selected], "contrastive swaps", limit=1)
    assert hit["version_id"] == selected["version_id"]
    assert hit["page"] == 2 and SECOND_PAGE in hit["quote"]
    assert lookup_evidence(library, project, [selected], "wordneverseen") == []
    with pytest.raises(LookupError):
        lookup_evidence(library, project, [selected, foreign], "contrastive swaps")
    with pytest.raises(LookupError):
        build_paper_packets(library, project, [selected, foreign])


def test_hypothesis_source_hash_and_text_revision_are_bound(tmp_path):
    library = LibraryStore(tmp_path)
    project = library.create_project("test corpus")["id"]
    selected = add_paper(library, project, "Paired retention", METHOD)
    stale = {**selected, "text_revision": selected["text_revision"] + 1}
    with pytest.raises(ValueError, match="page index changed"):
        build_paper_packets(library, project, [stale])
    path = library.pdf(project, selected["version_id"])
    path.write_bytes(path.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="source hash"):
        build_paper_packets(library, project, [selected])
