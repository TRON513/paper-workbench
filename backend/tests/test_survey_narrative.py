import hashlib
import json

from paper_workbench.survey_narrative import write_survey_narrative


def paper(index: int, quote: str) -> dict:
    quote = quote.strip()
    version_id = f"fixture-{index}"
    evidence_id = f"{version_id}:1:{hashlib.sha256(quote.encode()).hexdigest()[:16]}"
    return {
        "version": {"id": version_id, "title": f"Paper {index}", "page_count": 1},
        "fields": {
            "method": {"status": "located", "evidence": {"id": evidence_id, "version_id": version_id,
                                                        "page": 1, "quote": quote}},
        },
    }


class NarrativeModel:
    def __init__(self, *answers: dict):
        self.answers = iter(answers)
        self.payloads = []

    def complete_json(self, messages: list[dict]) -> str:
        self.payloads.append(json.loads(messages[1]["content"]))
        return json.dumps(next(self.answers), ensure_ascii=False)


def section(kind: str, citations: list[str], text: str | None = None) -> dict:
    if text is None:
        text = (
            "现有研究分别从输入侧和解码侧压缩视觉信息，需要结合实际部署位置分析收益。"
            "可按相同模型和数据集核对各方案在预填充和解码阶段对计算量的影响。"
        )
    return {"kind": kind, "paragraphs": [{"text": text, "evidence_ids": citations}]}


def test_narrative_spans_a_long_corpus_and_resolves_canonical_references() -> None:
    papers = [
        paper(index, "The method selects visual tokens before decoding under a fixed input budget. " * 5)
        for index in range(64)
    ]
    for record in papers:
        record["version"]["title"] = (
            "An experimental comparison of visual token pruning for efficient multimodal reasoning under varied compute budgets"
        )
        for field in ("pruning_boundary", "research_question"):
            record["fields"][field] = record["fields"]["method"]
    last_id = papers[-1]["fields"]["method"]["evidence"]["id"]
    model = NarrativeModel({"sections": [
        section("overview", ["E1", "E64"]),
        section("research_threads", ["E32", "E64"]),
        section("evidence_gaps", ["E64"]),
        section("next_steps", ["E1"]),
    ]})
    result = write_survey_narrative("哪些视觉剪枝设置可直接比较？", papers, model)
    assert result["status"] == "generated"
    assert len(model.payloads) == 1
    assert len({item["paper"] for item in model.payloads[0]["evidence"]}) == 64
    assert model.payloads[0]["evidence"][-1]["paper"] == "P64"
    assert result["sections"][0]["paragraphs"][0]["evidence_ids"][-1] == last_id


def test_narrative_retries_once_and_preserves_only_supported_sections() -> None:
    papers = [paper(1, "First quote with selection in decoding."), paper(2, "Second quote about fixed budget.")]
    model = NarrativeModel(
        {"sections": [
            section("overview", ["E1"]),
            section("research_threads", ["E1", "wrong"]),
            section("evidence_gaps", ["E2"]),
            section("next_steps", ["E1"], "方法含义尚不清楚。"),
        ]},
        {"sections": [section("research_threads", ["E1", "E2"])]},
    )
    traces = []
    result = write_survey_narrative("如何做对照？", papers, model, trace=lambda *entry: traces.append(entry))
    assert result["status"] == "partial"
    assert [item["kind"] for item in result["sections"]] == ["research_threads", "evidence_gaps"]
    assert len(model.payloads) == 2
    assert traces == [("narrative_writer", "running"), ("narrative_writer", "partial")]


def test_empty_or_offline_narrative_does_not_call_model() -> None:
    assert write_survey_narrative("问题", [], None) == {"status": "offline", "sections": []}
    model = NarrativeModel()
    assert write_survey_narrative("问题", [], model) == {"status": "unavailable", "sections": []}
    assert model.payloads == []


def test_large_local_narrative_keeps_exact_numbers_in_evidence() -> None:
    papers = [paper(1, "The method keeps 15% of visual tokens and retains 98.0% of baseline accuracy.")]
    bad_claim = "该方法保留了百分之九十八的视觉 Token。这个比例可以解释实验中的性能差异。"
    bad_decimal = "该方法保留了 98.0% 的视觉 Token。这是一个用于评估所保留信息量的指标。"
    model = NarrativeModel(
        {"sections": [section("overview", ["E1"], bad_claim), section("research_threads", ["E1"], bad_decimal)]},
        {"sections": [section("overview", ["E1"])]},
    )
    result = write_survey_narrative("如何解释压缩表现？", papers, model, qualitative=True)
    assert result["sections"] == [{
        "kind": "overview", "title": "总体判断",
        "paragraphs": [{"text": section("overview", ["E1"])["paragraphs"][0]["text"],
                        "evidence_ids": [papers[0]["fields"]["method"]["evidence"]["id"]]}],
    }]
    assert result["status"] == "partial"
