import json

import pytest

from paper_workbench.contracts import normalize_text
from paper_workbench.harness.model import ModelFailure
from paper_workbench.paper_cards import read_paper_card


class PaperLibrary:
    version_row = {
        "id": "v1", "paper_id": "p1", "title": "FastV: Visual Token Pruning",
        "sha256": "abc", "page_count": 7,
    }
    pages = [
        (1, "1 Introduction\nVisual token redundancy creates a computational bottleneck during inference."),
        (2, "2 Method\nWe propose FastV, which prunes visual tokens after layer 2 based on attention scores."),
        (3, "3 Experiments\nWe evaluate on two datasets with inference batch size 1.\n"
            "We conduct experiments on a single NVIDIA A40 using Greedy decoding."),
        (4, "Table 3. A caution about table ordering.\n"
            "Model Score\nUnrelated baseline 86.0\n"
            "Table 4. A-OKVQA 200 samples, with all methods evaluated on LLaVA-1.5.\n"
            "Model Total-Time GPU-Memory Score Latency/Example\n"
            "LLaVA-1.5-7B 1:09 15G 76.7 0.344s\n"
            "w/ k=0 R=50% 0:46 14G 75.3 0.230s\n"
            "LLaVA-1.5-13B 1:48 27G 82.0 0.539s\n"
            "w/ k=0 R=50% 1:08 26G 80.5 0.341s"),
        (5, "A. Ablation Studies\nWe conduct ablation experiments to evaluate the role of each design choice."),
        (6, "4 Limitations\nOur method cannot maintain accuracy if objects are too small.\n"
            "References\nWe propose an unrelated approach for handwritten equations."),
        (7, ""),
    ]

    def version(self, project, version, *, include_organization=False):
        assert (project, version) == ("project", "v1")
        return self.version_row

    def full_text(self, project, version):
        assert (project, version) == ("project", "v1")
        return self.pages


def test_card_reads_all_pdf_pages_and_preserves_exact_evidence():
    library = PaperLibrary()
    card = read_paper_card(library, "project", library.version_row)
    assert card["status"] == "evidence_only"
    assert card["scanned_pages"] == 7
    assert card["searchable_pages"] == 6
    assert card["model_pages"] == []
    assert card["sections"]["limitations"] == [6]
    assert "resources" in card["missing_fields"]
    assert "视觉 Token 剪枝" in card["topics"]
    assert "注意力排序" in card["topics"]
    pages = {index: normalize_text(text) for index, text in library.pages}
    for field in card["fields"]:
        for evidence in field["evidence"]:
            page = evidence["page"]
            assert evidence["quote"] in pages[page]
            assert evidence["pdf_path"].endswith(f"/versions/v1/pdf#page={page}")
            assert "handwritten equations" not in evidence["quote"]
    assert next(field for field in card["fields"] if field["field"] == "limitations")["evidence"][0]["page"] == 6


def test_experiment_table_keeps_model_condition_and_measurement_together():
    library = PaperLibrary()
    card = read_paper_card(library, "project", library.version_row)
    rows = card["experiment_rows"]
    assert [row["model"] for row in rows] == [
        "LLaVA-1.5-7B", "LLaVA-1.5-7B", "LLaVA-1.5-13B", "LLaVA-1.5-13B",
    ]
    assert {row["table"] for row in rows} == {"4"}
    accelerated = rows[-1]
    assert accelerated["condition"] == "w/ k=0 R=50%"
    assert accelerated["values"]["score"] == "80.5"
    assert accelerated["values"]["latency_per_example_seconds"] == "0.341"
    quote = accelerated["evidence"][0]["quote"]
    assert "A-OKVQA 200 samples" in quote
    assert "Latency/Example" in quote
    assert accelerated["row"] in quote
    assert "Unrelated baseline" not in quote


def test_model_card_rejects_mismatched_citations_and_unsupported_values():
    library = PaperLibrary()

    def complete(messages, max_tokens):
        evidence = json.loads(messages[1]["content"])["evidence"]
        method = next(key for key, entry in evidence.items() if entry["field"] == "method")
        if max_tokens == 520:
            return json.dumps({"fields": [{
                "field": "overview", "text": "方法依据浅层注意力分数筛选视觉词元。", "evidence_ids": [method],
            }]})
        assert max_tokens == 780
        setup = next(key for key, entry in evidence.items() if entry["field"] == "experimental_setup")
        fields = [
            {"field": "method", "text": "在第 200 层以注意力分数剪除视觉 Token。", "evidence_ids": [method]},
            {"field": "method", "text": "在第 2 层以注意力分数剪除视觉 Token。", "evidence_ids": [method]},
            {"field": "contribution", "text": "设计了基于注意力分数的视觉剪枝。", "evidence_ids": [setup]},
            {"field": "limitations", "text": "对小目标的识别精度可能下降。", "evidence_ids": ["missing"]},
        ]
        return json.dumps({"fields": fields})

    card = read_paper_card(library, "project", library.version_row, complete)
    assert card["status"] == "generated"
    assert set(card["model_pages"]).issubset({1, 2, 3, 5, 6})
    assert 2 in card["model_pages"]
    drafts = [field for field in card["fields"] if field["status"] == "model_draft"]
    assert [(field["field"], field["text"]) for field in drafts] == [
        ("overview", "方法依据浅层注意力分数筛选视觉词元。"),
        ("method", "在第 2 层以注意力分数剪除视觉 Token。"),
    ]
    assert drafts[0]["evidence"][0]["page"] == 2


def test_model_failure_keeps_literal_card_and_snapshot_mismatch_fails():
    library = PaperLibrary()

    def complete(messages, max_tokens):
        raise ModelFailure("provider unavailable")

    card = read_paper_card(library, "project", library.version_row, complete)
    assert card["status"] == "evidence_only"
    assert card["fields"]
    assert card["model_pages"] == []
    with pytest.raises(ValueError, match="research snapshot"):
        read_paper_card(library, "project", {**library.version_row, "sha256": "different"})
