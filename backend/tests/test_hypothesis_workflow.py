import json
from threading import Barrier, Lock

import pytest

from paper_workbench.harness.model import ModelFailure
from paper_workbench.hypothesis_public import PublicSearchUnavailable
from paper_workbench.hypothesis_workflow import run_hypothesis_workflow
from paper_workbench.run_store import BudgetExhausted


def sources(number: int, page: int = 2) -> dict:
    return {
        "version_id": f"v{number}", "title": f"Pruning paper {number}", "page": page,
        "quote": f"Paper {number}, page {page}: evidence describing pruning controls.",
        "pdf_path": f"/papers/v{number}/pdf#page={page}",
    }


def corpus() -> list[dict]:
    return [
        {"version_id": f"v{i}", "title": f"Pruning paper {i}", "fields": {"method": f"mechanism {i}"},
         "evidence": [sources(i)]}
        for i in range(1, 63)
    ]


def card(title: str, hypothesis: str, evidence_id: str) -> dict:
    return {
        "title": title, "hypothesis": hypothesis, "gap": "控制组未覆盖空间依赖。",
        "mechanism": hypothesis, "prior_work": "沿同一层测试已有选择规则。",
        "experiment": "固定层预算，对照普通排序、均匀替换和关系定向替换。",
        "predictions": ["需要成对证据时定向替换恢复表现", "仅有空间均匀性效应时二者相仿"],
        "falsifier": "两组在相同预算下恢复效果相同。",
        "evidence_ids": [evidence_id], "search_queries": ["author prior work"],
    }


class DebateFixture:
    def __init__(self, *, lookup_empty_on_followup=False, invalid_ids=False, cut_after_first=False):
        self.checkpoints = {}
        self.calls = []
        self.lookups = []
        self.opening = Barrier(2, timeout=5)
        self.lock = Lock()
        self.lookup_empty_on_followup = lookup_empty_on_followup
        self.invalid_ids = invalid_ids
        self.cut_after_first = cut_after_first

    def checkpoint(self, key, produce):
        if key in self.checkpoints:
            return self.checkpoints[key]
        value = produce()
        with self.lock:
            self.checkpoints[key] = value
        return value

    def lookup(self, query):
        self.lookups.append(query)
        if query == "targeted geometric pairing":
            return [] if self.lookup_empty_on_followup else [sources(42, 5)]
        return [sources(42, 4), sources(99)]

    def complete(self, messages, max_tokens):
        system, payload = messages[0]["content"], json.loads(messages[1]["content"])
        self.calls.append((system, payload))
        if "scope" in payload:
            self.opening.wait()
            assert len(payload["scope"]) == 62
            index, title, hypothesis = (0, "成对证据", "空间证据必须共存") if "理论提案" in system else (
                61, "累计成本", "调度成本掩盖排序收益",
            )
            return json.dumps({"cards": [card(title, hypothesis, payload["scope"][index]["evidence_ids"][0])]})
        if "candidates" in payload:
            return json.dumps({"checks": [
                {"id": item["id"], "queries": [f"critic query {item['id']}"]} for item in payload["candidates"]
            ]})
        if "你是反方 Agent。逐条" in system:
            if self.cut_after_first and payload["card"]["id"] == "H2":
                raise BudgetExhausted()
            retrieved = payload["retrieved"] or payload.get("public_retrieved", [])
            return json.dumps({"assessment": "应检查排除条件。", "objections": [{
                "claim": "检索命中论文考虑几何位置，需要控制空间覆盖。",
                "evidence_ids": [retrieved[0]["id"]],
                "check": "等预算下空间均匀性会改变结论吗？",
            }]})
        if "你是这条假设的作者" in system:
            return json.dumps({"card": payload["card"], "revision": "增加空间覆盖匹配控制组。"})
        if "你是独立裁判" in system:
            unresolved = payload["card"]["id"] == "H1" and payload["round"] == 1
            evidence_id = payload["retrieved"][0]["id"] if payload["retrieved"] else payload["card"]["evidence_ids"][0]
            return json.dumps({
                "status": "unresolved" if unresolved else "ready_to_test",
                "summary": "保留最近工作和可判别实验。",
                "evidence_ids": ["invented"] if self.invalid_ids else [evidence_id],
                "followup_query": "targeted geometric pairing" if unresolved else "",
                "followup_check": "可能存在明确成对证据干预" if unresolved else "",
                "resolutions": [{"id": item["id"], "resolution": "增加匹配的对照。"} for item in payload["objections"]],
            })
        assert "简报撰写" in system
        source = payload["cards"][0]["evidence"][0]["id"]
        return json.dumps({"brief": f"用逐层预算匹配对照检验两个可区分的解释。[{source}]"})

    def run(self, memory=None):
        return run_hypothesis_workflow(
            question="寻找剪枝研究中可验证的缺口。", papers=corpus(), lookup=self.lookup,
            complete=self.complete, checkpoint=self.checkpoint, memory=memory,
        )


def test_uses_full_scope_revises_only_material_objection_and_resumes_from_checkpoints():
    debate = DebateFixture()
    report = debate.run()
    assert report["coverage"] == {"papers": 62, "evidence_papers": 62, "reviewed": 2, "proposed": 2}
    assert debate.lookups == ["critic query H1", "critic query H2", "targeted geometric pairing"]
    first, second = report["cards"]
    assert [item["number"] for item in first["rounds"]] == [1, 2]
    assert [item["number"] for item in second["rounds"]] == [1]
    assert report["primary_card_id"] == "H1"
    assert report["partial"] is False
    assert first["status"] == second["status"] == "ready_to_test"
    assert first["objections"][0]["resolution"] == "增加匹配的对照。"
    assert {source["version_id"] for source in first["evidence"]} == {"v1", "v42"}
    assert all(source["pdf_path"].endswith(f"#page={source['page']}") for source in first["evidence"])
    call_count = len(debate.calls)
    assert debate.run() == report
    assert len(debate.calls) == call_count
    assert len(debate.lookups) == 3


def test_lookup_without_new_evidence_and_unavailable_citation_do_not_upgrade_cards():
    debate = DebateFixture(lookup_empty_on_followup=True, invalid_ids=True)
    report = debate.run()
    assert report["primary_card_id"] is None
    assert all(item["status"] == "unresolved" for item in report["cards"])
    first = report["cards"][0]
    assert len(first["rounds"]) == 1
    assert "未返回新的原页证据" in first["stop_reason"]
    assert report["cards"][1]["rounds"][0]["evidence_ids"] == []


def test_budget_cut_keeps_latest_reviewed_card_and_written_brief():
    report = DebateFixture(cut_after_first=True).run()
    assert report["partial"] is True
    assert "达到任务预算" in report["stop_reason"]
    assert report["coverage"]["reviewed"] == 1
    first, second = report["cards"]
    assert first["status"] == "unresolved"
    assert first["rounds"]
    assert second["status"] == "draft"
    assert report["brief"] == f"用逐层预算匹配对照检验两个可区分的解释。[{first['evidence'][0]['id']}]"


def test_project_memory_keeps_provenance_and_second_round_retains_pending_check():
    debate = DebateFixture()
    report = debate.run([
        {"id": "m1", "kind": "project_convention", "text": "比较必须固定逐层保留数。"},
        {"id": "m2", "kind": "prior_hypothesis", "text": "既有假设未验证。",
         "experiment": "比较相同层位的候选。",
         "evidence": [{**sources(2), "id": "history-only"}]},
        {"id": "m3", "kind": "unknown", "text": "意外来源。"},
    ])
    assert report["memory_ids"] == ["m1", "m2"]
    assert all([item["id"] for item in payload["project_memory"]] == ["m1", "m2"]
               for _, payload in debate.calls)
    memory = debate.calls[0][1]["project_memory"][1]
    assert memory["previous_sources"] == [{"version_id": "v2", "page": 2, "title": "Pruning paper 2"}]
    assert "history-only" not in json.dumps(report)
    second_round = next(payload for system, payload in debate.calls
                        if "你是反方 Agent。逐条" in system and payload["round"] == 2)
    assert second_round["question"] == "寻找剪枝研究中可验证的缺口。"
    assert second_round["card"]["pending_check"] == "可能存在明确成对证据干预"
    assert second_round["card"]["objections"][0]["claim"]
    assert second_round["prior_evidence"][0]["version_id"] == "v1"


@pytest.mark.parametrize("close_objection", [False, True])
def test_second_judge_must_resolve_prior_objection_by_id(close_objection):
    class Debate(DebateFixture):
        def complete(self, messages, max_tokens):
            reply = json.loads(super().complete(messages, max_tokens))
            system, payload = messages[0]["content"], json.loads(messages[1]["content"])
            if payload.get("card", {}).get("id") != "H1":
                return json.dumps(reply)
            if "逐条看原文" in system and payload["round"] == 2:
                reply["objections"] = []
            if "独立裁判" in system:
                if payload["round"] == 1:
                    reply["resolutions"] = []
                else:
                    assert [item["id"] for item in payload["objections"]] == ["R1O1"]
                    reply["resolutions"] = ([{
                        "id": "R1O1", "resolution": "补查发现了位置匹配控制。",
                        "evidence_ids": [payload["retrieved"][0]["id"]],
                    }] if close_objection else [])
            return json.dumps(reply)

    report = Debate().run()
    first = next(item for item in report["cards"] if item["id"] == "H1")
    assert first["status"] == ("ready_to_test" if close_objection else "unresolved")
    objection = first["objections"][0]
    assert bool(objection["resolution"]) == close_objection
    references = {item["id"]: item["page"] for item in first["evidence"]}
    assert [references[item] for item in objection["evidence_ids"]] == ([4, 5] if close_objection else [4])


@pytest.mark.parametrize("broken_reply", ['{"cards":', '{"cards": []}', '{"cards": [{}]}'])
def test_invalid_proposal_response_keeps_other_branch_and_marks_partial(broken_reply):
    class Debate(DebateFixture):
        def complete(self, messages, max_tokens):
            reply = super().complete(messages, max_tokens)
            return broken_reply if "理论提案" in messages[0]["content"] and '"scope":' in messages[1]["content"] else reply

    report = Debate().run()
    assert report["partial"] is True
    assert "一个独立提案路径未完成" in report["stop_reason"]
    assert [item["title"] for item in report["cards"]] == ["累计成本"]


def test_both_invalid_proposals_fail_instead_of_publishing_an_empty_report():
    def invalid_proposal(messages, max_tokens):
        return '{"cards": []}'

    with pytest.raises(ModelFailure, match="hypothesis_proposal_invalid"):
        run_hypothesis_workflow(
            question="寻找可验证的缺口。", papers=corpus(), lookup=lambda query: [],
            complete=invalid_proposal, checkpoint=lambda phase, produce: produce(),
        )


@pytest.mark.parametrize("references", [
    "", "[{source}] [E0000000000]", "[{source}] [Einvalid]", "[{source}] E12345",
    "[{source}]【EABCDE12345】", "[{source}", "[{source}, Einvalid]",
])
def test_commissioned_brief_with_missing_or_invalid_citations_falls_back(references):
    class Debate(DebateFixture):
        def complete(self, messages, max_tokens):
            if "简报撰写" not in messages[0]["content"]:
                return super().complete(messages, max_tokens)
            payload = json.loads(messages[1]["content"])
            source = payload["cards"][0]["evidence"][0]["id"]
            return json.dumps({"brief": "待校验简报。" + references.format(source=source)})

    report = Debate().run()
    assert report["partial"] is True
    assert report["primary_card_id"] == "H1"
    assert "待校验简报" not in report["brief"]
    assert "引用校验" in report["stop_reason"]


def test_commissioned_brief_accepts_grouped_citations_from_the_report():
    class Debate(DebateFixture):
        def complete(self, messages, max_tokens):
            if "简报撰写" not in messages[0]["content"]:
                return super().complete(messages, max_tokens)
            payload = json.loads(messages[1]["content"])
            first, second = payload["cards"][0]["evidence"][:2]
            return json.dumps({"brief": f"两条证据共同支持这项检查。[{first['id']}，{second['id']}]"})

    report = Debate().run()
    assert report["partial"] is False
    assert "两条证据共同支持这项检查" in report["brief"]


class PublicDebate(DebateFixture):
    def __init__(self, *, abstract_only=False, recent_unavailable=False):
        super().__init__(lookup_empty_on_followup=True)
        self.abstract_only = abstract_only
        self.recent_unavailable = recent_unavailable
        self.public_calls = []
        self.public_plans = []

    def public_lookup(self, query, lane):
        self.public_calls.append((lane, query))
        if lane == "recent" and self.recent_unavailable:
            raise PublicSearchUnavailable("test public index outage")
        number = len(self.public_calls)
        return [{
            "title": f"Public Paper {number} for {query}",
            "quote": f"Paper {number} studies a distinct selection mechanism under a bounded budget.",
            "source_url": f"https://arxiv.org/abs/2612.01{number:03d}v1",
            "locator": "Abstract" if self.abstract_only else "PDF p. 3",
            "published": "2026-12-01",
            "evidence_level": "abstract" if self.abstract_only else "full_text",
            "page": None if self.abstract_only else 3,
        }]

    def complete(self, messages, max_tokens):
        system, payload = messages[0]["content"], json.loads(messages[1]["content"])
        if "公开文献检索规划" in system:
            self.public_plans.append(payload)
            return json.dumps({
                "recent": ["visual compression token sparsity"],
                "cross_domain": ["submodular feature selection", "sensor placement information gain"],
                "followup": ["fallback optimal design"],
            })
        if "公开检索补查规划" in system:
            self.public_plans.append(payload)
            return json.dumps({"followup": ["diminishing returns complementarity"]})
        if "scope" in payload:
            assert "public_retrieved" not in payload
        if "简报撰写" in system and not self.abstract_only:
            assert len(payload["public_searches"]) == 5
            source = next(source for source in payload["cards"][0]["evidence"] if source.get("source_kind") == "public")
            return json.dumps({"brief": f"该公开方法的选取假设仍需受控验证。[{source['id']}]"})
        reply = json.loads(super().complete(messages, max_tokens))
        if "你是这条假设的作者" in system and payload["card"]["id"] == "H1":
            source = next((item for item in payload["public_retrieved"] if "cross_domain" in item["lanes"]), None)
            if source:
                reply["card"]["transfer"] = {
                    "source_mechanism": "使用基于边际信息增益的选择。",
                    "target_assumption": "成对视觉证据的边际贡献可以估计。",
                    "failure_boundary": "在反义线索或相互依赖时会失效。",
                    "prediction": "固定预算下配对样本的召回率更高。",
                    "evidence_ids": [source["id"]],
                }
        if "独立裁判" in system and payload["card"]["id"] == "H1":
            if payload["round"] == 1:
                assert payload["public_followup_choices"]["F1"] == "diminishing returns complementarity"
                reply["public_followup_id"] = "F1"
                # This free-form query is only for the local FTS index.
                reply["followup_query"] = "private unpublished baseline"
            elif payload["public_retrieved"]:
                reply["evidence_ids"] = [payload["public_retrieved"][0]["id"]]
        return json.dumps(reply)

    def run(self):
        return run_hypothesis_workflow(
            question="private research gap", papers=corpus(), lookup=self.lookup,
            complete=self.complete, checkpoint=self.checkpoint,
            public_topic="visual token pruning", public_lookup=self.public_lookup,
        )


def test_public_only_queries_are_durable_and_can_change_the_second_round():
    debate = PublicDebate()
    report = debate.run()
    assert report["partial"] is False
    assert debate.public_calls == [
        ("recent", "visual token pruning"), ("recent", "visual compression token sparsity"),
        ("cross_domain", "submodular feature selection"), ("cross_domain", "sensor placement information gain"),
        ("followup", "diminishing returns complementarity"),
    ]
    assert debate.lookups == ["critic query H1", "critic query H2", "private unpublished baseline"]
    assert all("private" not in json.dumps(plan) and "Pruning paper" not in json.dumps(plan)
               for plan in debate.public_plans)
    first = report["cards"][0]
    assert first["status"] == "ready_to_test"
    assert [round_["number"] for round_ in first["rounds"]] == [1, 2]
    assert first["rounds"][1]["public_query"] == "diminishing returns complementarity"
    public = report["public_research"]
    assert set(public["lane_statuses"].values()) == {"completed"}
    catalogue = {item["id"]: item for item in public["papers"]}
    assert catalogue[first["rounds"][1]["evidence_ids"][0]]["lane"] == "followup"
    assert catalogue[first["transfer"]["evidence_ids"][0]]["lane"] == "cross_domain"
    assert all(source == catalogue[source["id"]]
               for source in first["evidence"] if source.get("source_kind") == "public")
    assert debate.run() == report
    assert len(debate.public_calls) == 5


def test_public_abstract_alone_cannot_verify_method_overlap():
    report = PublicDebate(abstract_only=True).run()
    first = next(card for card in report["cards"] if card["id"] == "H1")
    assert first["status"] == "unresolved"
    assert "缺少可关联的原页证据" in first["stop_reason"]
    assert first["rounds"][-1]["evidence_ids"][0].startswith("P")
    assert "transfer" not in first


def test_provider_failure_keeps_independent_lanes_and_local_review():
    report = PublicDebate(recent_unavailable=True).run()
    assert report["partial"] is True
    statuses = report["public_research"]["lane_statuses"]
    assert statuses["recent"] == "unavailable"
    assert statuses["cross_domain"] == "completed"
    assert report["coverage"]["reviewed"] == 2


def test_same_public_excerpt_keeps_all_search_lanes():
    class Debate(PublicDebate):
        def public_lookup(self, query, lane):
            hit = super().public_lookup(query, lane)[0]
            if lane in ("recent", "cross_domain"):
                hit.update({
                    "source_url": "https://arxiv.org/abs/2612.01001v1",
                    "title": "Public pair selection",
                    "quote": "The authors test pair selection with a controlled replacement protocol.",
                })
            return [hit]

    report = Debate().run()
    hits = report["public_research"]["papers"]
    assert len(hits) == 2
    assert hits[0]["lanes"] == ["recent", "cross_domain"]
    transfer = report["cards"][0]["transfer"]
    assert transfer["evidence_ids"] == [hits[0]["id"]]


def test_combined_role_cannot_issue_unplanned_public_query():
    class Debate(PublicDebate):
        def complete(self, messages, max_tokens):
            system = messages[0]["content"]
            if "简报撰写" in system:
                return DebateFixture.complete(self, messages, max_tokens)
            reply = json.loads(super().complete(messages, max_tokens))
            if "独立裁判" in system:
                reply["public_followup_id"] = "search for private unpublished baseline"
            return json.dumps(reply)

    debate = Debate()
    report = debate.run()
    assert report["public_research"]["lane_statuses"]["followup"] == "not_run"
    assert all(lane != "followup" for lane, _ in debate.public_calls)
    assert "private unpublished baseline" in debate.lookups
