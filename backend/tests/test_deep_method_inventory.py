from paper_workbench.deep_method_inventory import build_method_inventory
from paper_workbench.deep_report import build_deep_report, deep_report_markdown


def card(card_id, title, *quotes, section=None):
    return {
        "id": card_id,
        "version_id": f"{card_id}-version",
        "title": title,
        "fields": [{
            "field": "method",
            "status": "source_verified",
            "evidence": [{
                "quote": quote,
                "page": offset,
                "pdf_path": f"/api/v1/projects/example/versions/{card_id}-version/pdf#page={offset}",
                "section": section,
            }],
        } for offset, quote in enumerate(quotes, 1)],
    }


def leaves(paper):
    return {match["path"][-1] for match in paper["matches"]}


def test_detects_owned_method_and_skips_baseline_or_comparison_signal():
    coverage = card(
        "coverage",
        "Visual Token Pruning in VLMs",
        "In this work, we propose visual token pruning optimized for local coverage. "
        "FastV [2] ranks by attention scores, a baseline technique.",
        "We propose k-center after excluding redundant visual tokens, unlike methods based on spectral structure.",
    )
    unrelated = card("other", "Decoding Information in Small Models",
                     "Existing methods use visual token merging or attention scores.", section="method")
    diversity = card(
        "diversity", "UninformativeFileName",
        "In addition, FastV [4] prunes to- tions are as follows: kens within a specific layer of the LLM "
        "based on the mag- • We introduce DivPrune, a token pruning method based on nitude of attention scores.",
        "We propose a diversity-based algorithm for pruning visual tokens.",
    )
    inventory = build_method_inventory([coverage, unrelated, diversity])
    assert inventory["scope_total"] == 3
    assert inventory["unclassified_ids"] == ["other"]
    first, _, last = inventory["papers"]
    assert leaves(first) == {"覆盖与锚点"}
    assert first["matches"][0]["evidence"]["pdf_path"].endswith("#page=2")
    assert leaves(last) == {"多样性与去重"}
    assert last["matches"][0]["evidence"]["page"] == 2


def test_classifies_full_collection_and_reports_unread_scope_in_markdown():
    cards = [
        card("survey", "A Survey of Token Compression for Efficient Multimodal Large Language Models",
             "We present a survey of token compression in multimodal models."),
        card("tome", "Token Merging: Your ViT But Faster", "We propose Token Merging (ToMe) to speed up vision transformers."),
        card("dive", "DIVE: Dynamic Iterative Visual Evidence Construction for Efficient Vision-Language Models",
             "We propose dynamic iterative visual evidence construction to reduce visual tokens in vision-language models."),
        card("mm", "MMTok: Multimodal Coverage Maximization for Efficient Inference of VLMs",
             "We propose multimodal coverage maximization for pruning visual tokens."),
        card("ivc", "IVC-Prune: Visual Token Pruning with Implicit Visual Coordinates",
             "We propose a prompt-aware visual token pruning strategy with implicit visual coordinates "
             "and use a two-stage pruning procedure."),
    ]
    missing = {"version_id": "failed-version", "title": "Missing PDF", "error": "pdf_unavailable_or_invalid"}
    scope = [{"version_id": paper["version_id"], "title": paper["title"]} for paper in cards] + [missing]
    result = build_deep_report("覆盖所有论文，按机制分类。", cards, scope=scope)
    inventory = result["method_inventory"]
    survey, tome, dive, mmtok, ivc = inventory["papers"]
    assert leaves(survey) == {"综述"}
    assert leaves(tome) == {"ViT Token 合并"}
    assert leaves(dive) == {"迭代证据构建"}
    assert leaves(mmtok) == {"覆盖与锚点"}
    assert leaves(ivc) == {"文本或查询引导", "空间结构与位置", "层位与分阶段压缩"}
    top = next(label for label in inventory["labels"] if label["path"] == ["视觉 Token 压缩"])
    assert top["count"] == 3 and top["card_ids"] == ["dive", "mm", "ivc"]
    assert inventory["missing"] == [missing]
    assert inventory["scope_total"] == 6 and inventory["classified_count"] == 5
    markdown = deep_report_markdown({
        "question": "覆盖所有论文，按机制分类。", "result": result, "status": "partial",
        "progress": {"completed": 5, "total": 6, "scanned_pages": 5, "model_pages": 0},
    }, "http://localhost:8000")
    assert "## 逐篇方法归类" in markdown and "缺少可用于归类的论文卡" in markdown
    for paper in cards:
        assert paper["title"] in markdown


def test_inventory_ignores_section_sampling_limit():
    cards = [
        card(str(index), f"Research report {index}", "We propose visual token pruning with positional bias correction.")
        for index in range(130)
    ]
    inventory = build_method_inventory(cards)
    assert len(inventory["papers"]) == 130
    assert inventory["classified_count"] == 130
    assert inventory["unclassified_count"] == 0
    assert all(label["count"] == 130 for label in inventory["labels"])


def test_coarse_classification_keeps_reusable_model_analysis_separate():
    paper = card(
        "coarse", "Visual Token Pruning in VLMs",
        "We propose a new procedure to eliminate redundant visual tokens.",
    )
    original = paper["fields"][0]
    summary = "该方法通过筛选压缩视觉词元，保留下游任务所需的信息。"
    paper["fields"].append({**original, "status": "model_draft", "text": summary})

    inventory = build_method_inventory([paper])

    assert inventory["classified_count"] == 1
    assert inventory["coarse_count"] == 1 and inventory["coarse_ids"] == ["coarse"]
    assert inventory["mechanism_count"] == 0
    result = inventory["papers"][0]
    assert leaves(result) == {"路线待细分"}
    assert result["analysis"] == {"text": summary, "sources": original["evidence"], "status": "model_draft"}
    assert result["matches"][0]["evidence"]["quote"] != summary


def test_metadata_and_unverified_model_prose_do_not_choose_a_method():
    title = "Contrastive decoding for hallucination mitigation in vision-language models"
    without_evidence = card("missing", title)
    without_evidence["abstract"] = title
    without_evidence["fields"] = [{"field": "method", "status": "model_draft", "text": title, "evidence": []}]
    from_body = card("from-body", title, "We propose pruning visual tokens using attention scores.")
    initial = build_method_inventory([without_evidence, from_body])
    assert initial["unclassified_ids"] == ["missing"]
    assert leaves(initial["papers"][1]) == {"注意力排序"}
    from_body["title"] = "sample.pdf"
    from_body["abstract"] = "This work presents a dataset."
    renamed = build_method_inventory([from_body])["papers"][0]
    assert renamed["matches"] == initial["papers"][1]["matches"]
