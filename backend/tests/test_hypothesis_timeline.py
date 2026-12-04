from paper_workbench.hypothesis_timeline import summarize_phase


def test_timeline_projects_only_research_artifacts():
    proposal = summarize_phase("proposal:theory", {
        "cards": [{
            "title": "成对视觉证据",
            "hypothesis": "<think>hidden nested reasoning</think>位置关系依赖两个区域。",
            "reasoning": "hidden card reasoning",
        }],
        "reasoning_content": "hidden model reasoning",
        "prompt": "hidden prompt",
    })
    assert proposal == {
        "summary": "形成 1 个候选假设。",
        "details": ["成对视觉证据 · 位置关系依赖两个区域。"],
    }
    assert summarize_phase("unexpected", {"summary": "arbitrary unrecognized artifact"}) == {}

    suggestion = summarize_phase("H1:round-1:judge", {
        "status": "ready_to_test",
        "summary": "已有能区分解释的对照。",
        "resolutions": [{"id": "R1O1", "resolution": "匹配层预算。"}],
        "internal_notes": "arbitrary internal content",
    })
    decision = summarize_phase("H1:round-1:decision", {
        "status": "unresolved",
        "summary": "关键异议仍需原文。",
        "followup_check": "对照两类方法的层预算。",
    })
    assert suggestion == {
        "summary": "裁判建议 · 待实验",
        "details": ["依据 · 已有能区分解释的对照。", "异议处理建议 · 匹配层预算。"],
    }
    assert decision == {
        "summary": "本轮判定 · 尚有争议",
        "details": ["依据 · 关键异议仍需原文。", "待查问题 · 对照两类方法的层预算。"],
    }


def test_timeline_links_only_canonical_retrieval_sources():
    abstract = {"id": "abstract", "title": "公开摘要", "source_url": "https://arxiv.org/abs/2612.03959v1"}
    original = {"id": "pdf", "title": "公开论文", "source_url": "https://arxiv.org/pdf/2612.03959v1#page=2", "page": 2}
    unexpected_host = {**abstract, "id": "host", "source_url": "https://arxiv.org.invalid/abs/2612.03959v1"}
    wrong_page = {**original, "id": "wrong", "page": 3}
    public = summarize_phase("public:cross_domain:1", {
        "query": "complementary evidence retrieval",
        "hits": [abstract, original, unexpected_host, wrong_page],
    })
    assert public["details"] == ["检索词 · complementary evidence retrieval"]
    assert public["sources"] == [{**abstract, "source_kind": "public"}, {**original, "source_kind": "public"}]
    assert summarize_phase("public:recent:1", {"available": False}) == {"summary": "公开索引暂不可用。"}

    local_pdf = "/api/v1/projects/00000000-0000-0000-0000-000000000001/versions/00000000-0000-0000-0000-000000000002/pdf#page=2"
    local = {"id": "local", "title": "本地论文", "pdf_path": local_pdf, "page": 2}
    assert summarize_phase("H2:round-2:lookup-0", [local, wrong_page])["sources"] == [local]
