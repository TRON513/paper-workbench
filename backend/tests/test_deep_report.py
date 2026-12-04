import json

from paper_workbench.deep_report import build_deep_report, deep_report_markdown
from paper_workbench.harness.model import ModelFailure


def card(card_id, fields=(), topics=(), rows=()):
    return {
        "id": card_id, "title": f"Paper {card_id}", "version_id": card_id, "paper_id": card_id,
        "topics": list(topics), "fields": list(fields), "experiment_rows": list(rows),
        "scanned_pages": 3, "model_pages": [1, 2], "status": "evidence_only",
    }


def source(quote, page=2):
    return {"quote": quote, "page": page, "pdf_path": f"/api/v1/projects/p/versions/v/pdf#page={page}"}


def field(name, quote, status="source_verified"):
    return {"field": name, "text": quote, "status": status, "evidence": [source(quote)]}


def test_deep_report_classification_and_measurement_keep_conditions_together():
    header = "Method Score Latency/Example"
    row = "FastV 75.3 0.230s"
    paper = card(
        "one",
        topics=("机制 A", "机制 B", "机制 A"),
        rows=[
            {"status": "source_verified", "table": "4", "header": header, "row": row,
             "evidence": [source(f"Table 4. {header} {row}")]},
            {"status": "source_verified", "header": header, "row": row,
             "evidence": [source(header), source(row, page=3)]},
        ],
        fields=[
            field("experimental_setup", "We used a single A40 GPU."),
            field("experimental_measurement", "Latency was 0.2s in our tests."),
            field("experimental_measurement", "On A-OKVQA with a single A40, latency was 0.4s."),
            field("experimental_measurement", "On POPE with a single A40, latency was 0.3s.", "needs_review"),
        ],
    )
    report = build_deep_report("哪些实验能对照？", [paper, card("two")])
    assert report["narrative_status"] == "evidence_only"
    assert report["topics"] == [
        {"label": "机制 A", "count": 1, "card_ids": ["one"]},
        {"label": "机制 B", "count": 1, "card_ids": ["one"]},
        {"label": "待归类", "count": 1, "card_ids": ["two"]},
    ]
    assert [(item["status"], item["excerpt"]) for item in report["experiments"]] == [
        ("source_verified", row),
        ("same_passage", "On A-OKVQA with a single A40, latency was 0.4s."),
    ]
    assert report["card_titles"]["two"] == "Paper two"
    download = deep_report_markdown({
        "question": "哪些实验能对照？", "status": "completed", "result": report,
        "progress": {"completed": 2, "total": 2, "scanned_pages": 6, "model_pages": 0},
    }, "http://localhost:8000")
    assert row in download and "On A-OKVQA with a single A40" in download
    assert "http://localhost:8000/api/v1/projects/p/versions/v/pdf#page=2" in download


def test_deep_report_model_uses_pinned_sources_with_evidence_for_missing_sections():
    first = "The approach removes visual tokens by comparing the received attention at a decoder layer."
    second = "The method preserves visual regions with coverage and selects tokens near unrepresented details."
    text = "方法分别使用接收注意力和覆盖信息来选择视觉 Token。复现时应分别固定剪枝位置和保留预算，再评估各个测试集。"
    calls = []

    def complete(messages, max_tokens):
        calls.append(max_tokens)
        payload = json.loads(messages[1]["content"])
        assert payload["sampled_card_count"] == 2
        evidence_ids = [item["id"] for item in payload["evidence"]]
        paragraph = {"text": text, "evidence_ids": evidence_ids}
        if payload["kind"] == "overview":
            paragraph["evidence_ids"] = ["E42"]
        elif payload["kind"] == "evidence":
            paragraph["text"] += "另一项研究报告时延降低 40%。"
        elif payload["kind"] == "next":
            paragraph["text"] = "建议对比两篇论文的选择规则，在同一种后端上固定剪枝位置。用同样的跨层平均保留量计算视觉计算开销。"
        return json.dumps({"paragraphs": [paragraph]})

    report = build_deep_report("比较选择机制", [
        card("one", [field("method", first)], ["注意力排序"]),
        card("two", [field("method", second)], ["覆盖与多样性"]),
    ], complete)
    assert len(calls) == 6
    assert report["narrative_status"] == "partial"
    assert len(report["sections"]) == 4
    methods = report["sections"][1]
    assert methods["text"] == text
    assert set(methods["card_ids"]) == {"one", "two"}
    assert {value["quote"] for value in methods["sources"]} == {first, second}
    assert report["sections"][2]["text"] == ""
    assert report["missing_sections"] == ["研究概览", "实验口径与证据边界"]


def test_deep_report_preserves_structured_results_if_provider_fails():
    def complete(messages, max_tokens):
        raise ModelFailure("provider_unavailable")

    report = build_deep_report("如何选择？", [
        card("one", [field("method", "We propose a visual-token strategy using spatial coverage.")], ["空间覆盖"]),
    ], complete)
    assert report["narrative_status"] == "evidence_only"
    assert report["sections"][1]["card_ids"] == ["one"]
    assert not any(section["text"] for section in report["sections"])
    assert report["topics"][0]["count"] == 1


def test_deep_report_retries_truncated_draft_and_keeps_citations_out_of_prose():
    calls = []
    text = "现有来源给出了视觉 Token 的筛选阈值。建议固定基线与处理位置，再比较不同预算下的成本和准确率。"

    def complete(messages, max_tokens):
        payload = json.loads(messages[-1]["content"])
        kind = payload["kind"]
        calls.append(kind)
        if kind == "methods" and calls.count(kind) == 1:
            raise ModelFailure("model_output_truncated")
        if kind == "methods":
            assert "上次提交" in payload["task"]
            return json.dumps({"paragraphs": [{"text": text, "evidence_ids": ["E1"]}]})
        return json.dumps({"paragraphs": [{"text": "E1 表明 " + text, "evidence_ids": ["E1"]}]})

    report = build_deep_report("如何选择？", [
        card("one", [field("method", "We select visual tokens by the given threshold.")]),
    ], complete)
    assert calls == ["methods", "evidence", "next", "overview", "methods", "evidence"]
    assert report["narrative_status"] == "partial"
    assert "sources" not in report["sections"][0]
    assert report["sections"][1]["text"] == text


def test_deep_report_rejects_shared_recovery_when_only_one_paper_supports_it():
    draft = "两篇论文均通过回收视觉 Token 恢复细节。可以在固定输入和预算下比较方法的输出表现。"

    def complete(messages, max_tokens):
        return json.dumps({"paragraphs": [{"text": draft, "evidence_ids": ["E1", "E2"]}]})

    report = build_deep_report("比较方法", [
        card("one", [field("method", "We prune visual tokens using the attention ranking.")]),
        card("two", [field("method", "We recycle tokens to reconstruct the pruned signals.")]),
    ], complete)
    assert report["narrative_status"] == "evidence_only"
    assert draft not in report["sections"][1]["text"]


def test_chapter_agents_write_from_ivc_prune_contribution_and_pin_paragraph_citations():
    quote = ("We present the first theoretical analysis that LVLMs implicitly establish visual coordinate "
             "systems through RoPE's mathematical structure. IVC-Prune is a training-free strategy that "
             "preserves both IVC tokens and semantically relevant tokens.")
    analysis = "作者认为 RoPE 能为视觉词元提供隐式坐标，并提出两阶段免训练剪枝来保留位置和语义信息。"
    ivc = card("ivc", [
        {"field": "contribution", "text": analysis, "status": "model_draft", "evidence": [source(quote)]},
        field("method", "IVC-Prune selects visual anchors based on relative coordinates and then retains semantically relevant tokens."),
        field("experimental_setup", "We evaluate IVC-Prune on several vision-language architectures and benchmarks."),
    ], ["空间锚点"])
    ivc["title"] = "IVC-Prune: Visual Token Pruning"
    other = card("control", [
        field("method", "We prune visual tokens using decoder attention ranking."),
        field("experimental_setup", "This experiment uses a single A40 GPU."),
    ], ["注意力排序"])
    text_by_kind = {
        "methods": "IVC-Prune 把位置锚点和语义筛选安排在不同阶段。注意力排序则按解码器信号选择，复现时应控制筛选发生的阶段。",
        "evidence": "目前可核对的片段给出了评估架构和基准的范围，但缺少成对的相同预算结果。跨论文的速度比较需要回查计时阶段和硬件配置。",
        "next": "在同一种模型和样本上对照仅用注意力筛选与保留坐标锚点的做法。固定视觉词元数量，分别记录空间关系题的准确率和各阶段时延。",
        "overview": "两项工作都在缩减视觉输入，选择依据有别。IVC-Prune 把空间锚点作为独立的保留目标，值得用空间关系题单独检验其作用。",
    }
    notes, calls = {}, []

    def complete(messages, max_tokens):
        payload = json.loads(messages[-1]["content"])
        kind = payload["kind"]
        calls.append(kind)
        if kind == "methods":
            contribution = next(item for item in payload["evidence"] if item["field"] == "contribution")
            assert contribution["card_analysis"] == analysis
            assert contribution["quote"] == quote
        if kind == "overview":
            assert set(payload["chapter_notes"]) == {"研究路线与机制", "实验口径与证据边界", "待验证的对照实验"}
        evidence_ids = list({item["title"]: item["id"] for item in payload["evidence"]}.values())
        return json.dumps({"paragraphs": [{"text": text_by_kind[kind], "evidence_ids": evidence_ids}]})

    report = build_deep_report("IVC-Prune 的主要贡献和可复现实验是什么？", [ivc, other], complete,
                               on_section=notes.__setitem__)
    assert calls == ["methods", "evidence", "next", "overview"]
    assert report["narrative_status"] == "generated"
    assert report["report_input_cards"] == 2
    assert report["missing_sections"] == []
    assert report["sections"][1]["text"] == text_by_kind["methods"]
    sources = report["sections"][1]["paragraphs"][0]["sources"]
    assert {item["card_id"] for item in sources} == {"ivc", "control"}
    assert all(item["pdf_path"].endswith("#page=2") for item in sources)

    calls.clear()
    resumed = build_deep_report("IVC-Prune 的主要贡献和可复现实验是什么？", [ivc, other], complete,
                                prior_sections={key: value for key, value in notes.items() if key != "overview"})
    assert resumed == report
    assert calls == ["overview"]


def test_copied_chinese_excerpt_cannot_be_presented_as_agent_prose():
    quote = "我们将视觉序列按照隐式坐标划分成网格，并在剪枝前保存代表性锚点。该操作保留了空间线索和局部纹理信息。"

    def complete(messages, max_tokens):
        return json.dumps({"paragraphs": [{"text": quote, "evidence_ids": ["E1"]}]})

    report = build_deep_report("说明视觉锚点是如何选择的。", [card("one", [field("method", quote)])], complete)
    assert report["narrative_status"] == "evidence_only"
    assert not any(section["text"] for section in report["sections"])
