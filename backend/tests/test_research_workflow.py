from __future__ import annotations

import json

import pytest

from paper_workbench.contracts import Observation
from paper_workbench.reporting import verified_cell
from paper_workbench.harness.research_workflow import build_research

GRAPH_METHOD = "The model uses sparse graph retrieval over paper citations."
ATTENTION_METHOD = "The model uses dense attention over all candidate passages."


def paper(version_id: str, title: str, text: str, field_id: str = "method") -> dict:
    source = verified_cell(
        "fixture-project", version_id,
        Observation(field_id=field_id, value=text, page=1, quote=text), [text],
    )
    return {"version": {"id": version_id, "title": title, "page_count": 1}, "fields": {field_id: source}}


class MockRoleModel:
    def __init__(self, roles):
        self.roles = iter(roles)
        self.calls = 0

    def complete_json(self, messages: list[dict]) -> str:
        self.calls += 1
        result = next(self.roles)(json.loads(messages[-1]["content"]))
        return json.dumps(result, ensure_ascii=False)


def accept(row):
    return {"id": row["id"], "support": row["evidence"][0]["quote"], "verdict": "supported"}


def test_survey_thematic_summary_requires_auditor_and_known_sources() -> None:
    papers = [paper("A", "Graph", GRAPH_METHOD), paper("B", "Attention", ATTENTION_METHOD)]
    summary = "图检索使用稀疏引用关系。"

    def synthesize(payload):
        first, second = (item["id"] for item in payload["evidence"])
        return {"items": [
            {"section": "approaches", "summary": summary, "label": "候选片段的筛选策略", "evidence_ids": [first]},
            {"section": "approaches", "summary": "使用注意力对所有候选片段评分。", "evidence_ids": [second]},
            {"section": "approaches", "summary": "虚构来源的说法", "evidence_ids": ["E999"]},
            {"section": "approaches", "summary": "速度提高了 500%", "evidence_ids": [first]},
        ]}

    def audit(payload):
        draft, unverified = payload["draft"]
        assert draft["summary"] == summary
        assert len(draft["evidence"]) == 1
        assert "title" not in draft["evidence"][0]
        forged = {**accept(unverified), "support": draft["evidence"][0]["quote"]}
        return {"checks": [accept(draft), forged]}

    model = MockRoleModel([synthesize, audit])
    trace = []
    result = build_research("field_survey", "比较方法", papers, model, max_model_calls=2,
                            trace=lambda role, status: trace.append((role, status)))
    assert result["model_calls"] == model.calls == 2
    assert result["coverage"] == {"total": 2, "with_evidence": 2}
    approaches = next(section for section in result["sections"] if section["kind"] == "approaches")
    first_item, second_item = approaches["items"]
    assert first_item == {"text": f"Graph · {summary}", "label": "候选片段的筛选策略", "origin": "synthesis",
                          "evidence_ids": [papers[0]["fields"]["method"]["evidence"]["id"]]}
    assert second_item["origin"] == "extractive"
    assert second_item["text"].endswith(ATTENTION_METHOD)
    assert result["evidence_coverage"] == {"with_method": 2, "represented": 2, "synthesized": 1,
                                          "unrepresented_version_ids": []}
    assert trace.count(("reviser", "skipped")) == 1
    assert ("reviser", "running") not in trace


def test_discussion_fills_available_sections_and_excludes_results_as_mechanism_proof() -> None:
    method = paper("A", "Graph", GRAPH_METHOD)
    evaluation = paper("A", "Graph", "We evaluate citation search with a labeled reference collection.", "dataset")
    method["fields"].update(evaluation["fields"])
    result_only = paper("B", "Other", "Our method significantly outperforms the baseline.")

    def synthesize(payload):
        sources = {item["quote"]: item["id"] for item in payload["evidence"]}
        return {"items": [
            {"section": "methods", "evidence_ids": [sources[GRAPH_METHOD]], "summary": "图检索利用论文引用。"},
            {"section": "differences", "evidence_ids": [sources[GRAPH_METHOD], sources["Our method significantly outperforms the baseline."]],
             "summary": "第二篇采用密集注意力。"},
        ]}

    def audit(payload):
        draft, = payload["draft"]
        assert draft["section"] == "methods"
        return {"checks": [accept(draft)]}

    model = MockRoleModel([synthesize, audit])
    report = build_research("paper_discussion", "比较检索机制", [method, result_only], model,
                            max_model_calls=2, trace=lambda *_: None)
    sections = {section["kind"]: section["items"] for section in report["sections"]}
    assert sections["methods"][0]["text"] == "Graph · 图检索利用论文引用。"
    assert "labeled reference collection" in sections["results"][0]["text"]
    assert sections["differences"] == []
    assert "缺少可用证据：实验与结果" not in report["gaps"]


@pytest.mark.parametrize("reject_unknown", [False, True])
def test_rejected_synthesis_uses_single_bounded_extractive_revision(reject_unknown) -> None:
    papers = [paper("A", "Graph", GRAPH_METHOD), paper("B", "Attention", ATTENTION_METHOD)]

    def synthesize(payload):
        source = payload["evidence"][0]["id"]
        return {"items": [
            {"section": "differences", "evidence_ids": [source], "summary": "不可用单篇证据比较两篇。"},
            {"section": "methods", "evidence_ids": [source], "summary": "未经核验的语义总结。"},
        ]}

    def audit(payload):
        draft, = payload["draft"]
        check = {"id": "C999" if reject_unknown else draft["id"], "support": "", "verdict": "insufficient"}
        return {"checks": [check]}

    def revise(payload):
        assert "differences" not in payload["sections"]
        return {"items": [
            {"section": "methods", "evidence_ids": [payload["evidence"][0]["id"]], "quote": GRAPH_METHOD},
        ]}

    model = MockRoleModel([synthesize, audit, revise])
    result = build_research("paper_discussion", "比较方法", papers, model, max_model_calls=3,
                            trace=lambda *_: None)
    assert result["model_calls"] == model.calls == 3
    assert next(stage for stage in result["stages"] if stage["role"] == "reviser")["status"] == "completed"
    assert next(section for section in result["sections"] if section["kind"] == "differences")["items"] == []
    assert "未经核验" not in json.dumps(result, ensure_ascii=False)
    items = next(section for section in result["sections"] if section["kind"] == "methods")["items"]
    assert len(items) == 2 and items[0]["text"].endswith(GRAPH_METHOD)


def test_quantitative_summary_cannot_swap_papers_and_synthesis_resumes() -> None:
    papers = [paper("A", "Graph", GRAPH_METHOD),
              paper("B", "Attention", "Latency decreased by 20% on an NVIDIA A100.", "result")]
    numeric = paper("A", "Graph", "Latency decreased by 10% on an NVIDIA A40.", "result")
    papers[0]["fields"].update(numeric["fields"])
    question = "比较图检索和稠密注意力的推理表现"
    checkpoints = []

    def synthesize(payload):
        sources = {entry["quote"]: entry["id"] for entry in payload["evidence"]}
        result_ids = [sources[paper["fields"]["result"]["evidence"]["quote"]] for paper in papers]
        return {"items": [
            {"section": "results", "evidence_ids": result_ids, "summary": "A 加速 20%，B 加速 10%。"},
            {"section": "results", "evidence_ids": result_ids[:1], "summary": "在 NVIDIA A40 上加速 20%。"},
            {"section": "methods", "evidence_ids": [sources[GRAPH_METHOD]], "summary": "通过论文引用做稀疏检索。"},
        ]}

    def stop_after_first(snapshot):
        checkpoints.append(json.loads(json.dumps(snapshot)))
        raise RuntimeError("simulated worker stop")

    with pytest.raises(RuntimeError, match="simulated worker stop"):
        build_research("paper_discussion", question, papers, MockRoleModel([synthesize]), max_model_calls=2,
                       trace=lambda *_: None, save_state=stop_after_first)

    def audit(payload):
        draft, = payload["draft"]
        assert draft["section"] == "methods"
        return {"checks": [accept(draft)]}

    trace = []
    finished = []
    model = MockRoleModel([audit])
    result = build_research("paper_discussion", question, papers, model, max_model_calls=1,
                            trace=lambda *args: trace.append(args), resume_state=checkpoints[0], save_state=finished.append)
    assert model.calls == 1 and result["model_calls"] == 2
    assert all(role != "synthesizer" for role, _ in trace)
    results = next(section["items"] for section in result["sections"] if section["kind"] == "results")
    assert {item["text"] for item in results} == {
        "Graph · Latency decreased by 10% on an NVIDIA A40.",
        "Attention · Latency decreased by 20% on an NVIDIA A100.",
    }
    assert all(item["origin"] == "extractive" for item in results)
    duplicate = build_research("paper_discussion", question, papers, MockRoleModel([]), max_model_calls=0,
                               trace=lambda *_: pytest.fail("Completed workflow should not emit a role"), resume_state=finished[-1])
    assert duplicate == result
