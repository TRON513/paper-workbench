from paper_workbench.deep_method_inventory import build_method_inventory
from paper_workbench.hallucination_taxonomy import hallucination_matches


def method(text):
    return text.casefold(), {"field": "method", "quote": text, "page": 4, "pdf_path": "/api/paper#page=4"}


def leaves(*descriptions):
    return {item["path"][-1]: item["evidence"] for item in hallucination_matches(list(descriptions))}


def test_owned_mechanism_supports_an_inference_and_a_visual_grounding_assignment():
    source = method("We propose cross-layer visual anchors to mitigate hallucination in multimodal large language models.")
    assert leaves(source) == {"层级与因果路径干预": source[1], "显著区域与视觉锚点": source[1]}


def test_routes_keep_evidence_and_apply_several_labels():
    detection = method("We propose Bayesian detection of object hallucinations in vision-language models.")
    assert leaves(detection) == {"探针与评分": detection[1]}

    main = method("We propose cross-modal multi-agent collaboration to reduce hallucinations.")
    excerpt = method("We propose post-hoc verification and correct generated answers to reduce visual hallucinations.")
    assert leaves(main, excerpt) == {"生成后核验与修订": excerpt[1], "多智能体交叉核验": main[1]}

    scope = method("We propose preference tuning for faithful MLLMs.")
    training = method("We construct a preference dataset for object hallucination.")
    assert leaves(scope, training) == {"偏好对齐与监督微调": scope[1], "数据构建与增强": training[1]}


def test_comparison_to_a_benchmark_does_not_create_a_benchmark_assignment():
    source = method("We propose a method for hallucination mitigation in large vision-language models.")
    excerpt = method("We use the existing benchmark for object hallucinations.")
    assert leaves(source, excerpt) == {"路线待细分": source[1]}


def test_named_heading_in_method_text_does_not_override_logit_steering():
    heading = "VEGAS: Vision Encoder Attention Guided (11) Adaptive Steering."
    body = "VEGAS employs adaptive logits steering to reduce object hallucinations."
    result = build_method_inventory([{
        "id": "vegas", "title": heading, "version_id": "v1",
        "fields": [{"field": "method", "status": "source_verified", "evidence": [
            {**method(heading)[1], "section": "method"}, {**method(body)[1], "section": "method"},
        ]}],
    }])
    match, = result["papers"][0]["matches"]
    assert match["path"][-1] == "输出 Logit 校准"
    assert match["evidence"]["quote"] == body


def test_pruning_or_text_hallucination_alone_does_not_enter_the_vlm_hallucination_tree():
    pruning = method("We propose visual token pruning in large vision-language models.")
    excerpt = method("We propose a contrastive logit criterion to rank visual tokens.")
    assert leaves(pruning, excerpt) == {}
    assert leaves(method("We propose detecting hallucinations in generated medical text with contrastive decoding.")) == {}


def test_survey_is_grouped_without_copying_individual_paper_methods():
    survey = method("We present a survey of object hallucinations in large vision language models.")
    excerpt = method("We discuss contrastive decoding and preference optimization.")
    assert leaves(survey, excerpt) == {"综述": survey[1]}


def test_method_inventory_requires_explicit_compression_for_mixed_papers():
    scope = method("Vision-language models are prone to object hallucinations.")[1]
    owned = "We propose cross-modal fusion enhancement and select visual tokens based on attention scores."
    comparison = "We propose post-hoc verification instead of contrastive decoding or preference optimization."
    compressed = "We propose pruning visual tokens using attention scores to reduce FLOPs."
    cards = []
    for index, evidence in enumerate([owned, comparison, compressed]):
        cards.append({
            "id": str(index), "title": "Study", "version_id": f"v{index}",
            "fields": [
                {"field": "problem", "status": "source_verified", "evidence": [scope]},
                {"field": "method", "status": "source_verified", "evidence": [method(evidence)[1]]},
            ],
        })
    result = build_method_inventory(cards)
    assert [[match["path"][-1] for match in row["matches"]] for row in result["papers"]] == [
        ["视觉语义与跨模态融合"], ["生成后核验与修订"], ["注意力排序"],
    ]
    assert result["coarse_ids"] == []
