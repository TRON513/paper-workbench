"""Recognize paper-owned mechanisms for visual hallucination research."""
from __future__ import annotations

import re
from collections.abc import Sequence


_ROOT = "视觉语言模型幻觉"
_DECODING = "推理时干预"
_GROUNDING = "视觉证据增强"
_VERIFY = "核验与纠错"
_TRAINING = "训练与数据"
_ASSESSMENT = "评测与成因"
_DETECTION = "幻觉检测与拒答"

_VISUAL_SCOPE = re.compile(
    r"\b(?:mllms?|lvlms?|vlms?|(?:vision|visual)[- ]?language|multi[- ]?modal|"
    r"object hallucinations?|visual (?:attention|grounding|tokens?|hallucinations?|multi[- ]agent)|"
    r"image grounding|visually grounded|cross[- ]modal multi[- ]agent collaboration)\b|"
    r"多模态|视觉语言|视觉幻觉|物体幻觉",
)
_HALLUCINATION = re.compile(
    r"\bhallucinat\w*\b|(?:\bfaithful\b.{0,35}\b(?:decoding|mllms?|lvlms?|vlms?)\b)|"
    r"\b(?:late[- ]layer textual bias|unnecessary abstention|seeing but not believing|"
    r"discon-?\s*nect between visual attention and answer correctness)\b|"
    r"幻觉|忠实解码",
)
_SURVEY = re.compile(
    r"\b(?:we (?:survey|systematically review)|(?:our|this) (?:systematic )?survey "
    r"(?:presents?|provides?|covers?|focuses?)|(?:we|this work) (?:presents?|provides?) "
    r"a (?:comprehensive |systematic )?(?:survey|tutorial))\b"
    r"|本文(?:综述|系统回顾)",
)
_COARSE = "路线待细分"
_HALLUCINATION_OBJECTIVE = re.compile(
    r"\b(?:suffer\w* from|prone to|tendency to|leads? to|to (?:mitigate|reduce|detect|address|alleviate))\b"
    r".{0,90}\bhallucinat\w*\b|"
    r"\bhallucinat\w*\b.{0,45}\b(?:mitigation|remains? a|challenge|problem|undermine\w*|snowballing)\b|"
    r"幻觉(?:缓解|检测|问题)|(?:缓解|抑制|识别|检测).{0,18}幻觉",
)

_RULES = tuple(
    ((_ROOT, branch, label), re.compile(pattern)) for branch, label, pattern in (
        (_DECODING, "对比与残差解码",
         r"\b(?:contrastive (?:decoding(?! coefficient)|alignment|logit\w*)|residual decoding)\b|对比解码|残差解码"),
        (_DECODING, "输出 Logit 校准",
         r"\b(?:token[- ]?logit augmentation|(?:next[- ]token|output) logit calibration|"
         r"adaptive logits? steering|adjust\w* (?:the )?output logits by combining)\b|输出\s*logit\s*校准"),
        (_DECODING, "注意力校准与干预",
         r"\b(?:attention (?:calibration|imbalance rectification|interventions?|perturbation|redistribution|reallocation|"
         r"distraction correction|enrichment|reshaping)|attention[- ]head (?:intervention|energy[- ]aware)|"
         r"multi[- ]head causal intervention|inter[- ]layer visual attention discrepancy|attention[- ]aware truth[- ]guided|"
         r"(?:amplif\w*|suppress\w*|reweight\w*) (?:the |selected )?attention heads?|"
         r"(?:perturb\w*|mask\w*) (?:the )?visual attention|"
         r"token[- ]asymmetric filtering|(?:adds?|appl\w+) (?:the |a )?(?:fixed |additive )?bias to .{0,30}attention logits)\b|"
         r"注意力(?:校准|失衡修正|干预|扰动)"),
        (_DECODING, "激活与隐空间修正",
         r"\b(?:(?:latent|adaptive|activation|adaptive residual[- ]update) steering|"
         r"(?:steer\w*|modulat\w*) (?:the |model |decoder )?(?:activations?|hidden states?)|"
         r"(?:uncertainty[- ]aware )?subspace rectification|rectified flow intervention|residual[- ]stream intervention|"
         r"manifold[- ]guided adaptive projection|learns a language[- ]prior subspace|"
         r"residual[- ]update directed decoding|residual updates.{0,65}adaptive.{0,25}gate|"
         r"(?:intermediate )?representation injection)\b|"
         r"激活引导|激活操纵|隐空间修正|子空间修正"),
        (_DECODING, "层级与因果路径干预",
         r"\b(?:causal route gating|conflict[- ]aware text[- ]route gat|route[- ]specific gating|"
         r"prefill[- ]time intervention|layer[- ]wise denoising decoding|"
         r"layer[- ]wise integration and suppression|cross[- ]layer visual anchors|"
         r"(?:dual[- ]path|multi[- ]path|all[- ]path) (?:attention|hallucination) intervention|"
         r"attention logits at the final prompt query)\b|因果路径门控|预填充干预|分层降噪解码"),
        (_DECODING, "KV 缓存修正",
         r"\b(?:(?:key[- ]?value|kv(?:[- ]cache)?) refinement|(?:spatial[- ]aware|depth and spatial aware) cache refinement|"
         r"(?:refin\w*|augment\w*) (?:the (?:model.s )?internal |the transformer.s )?(?:kv|key[- ]?value) cache)\b|KV\s*缓存修正"),
        (_DECODING, "上下文锚定", r"\b(?:attention sink[- ]based context anchoring|context anchoring method|adaptive context anchor)\b|上下文锚定"),
        (_GROUNDING, "显著区域与视觉锚点",
         r"\b(?:(?:saliency[- ]driven|saliency[- ]guided) (?:perceptual )?(?:realignment|grounding|reinforcement)|"
         r"cross[- ]layer visual anchors|adaptive visual reinforcements?|"
         r"(?:enhanc\w*|reinforc\w*) (?:semantically )?core visual regions)\b|显著区域对齐|视觉锚点|自适应视觉强化"),
        (_GROUNDING, "视觉语义与跨模态融合",
         r"\b(?:cross[- ]modal fusion enhancement|revealing visual semantics in vision tokens|"
         r"semantic information embedded within vision tokens|synergistic visual calibration|"
         r"(?:vision|visual) token manipulation|adaptive information flow|(?:object|region)[- ]grounded re[- ]?reading)\b|"
         r"跨模态融合增强|视觉词元操控|自适应信息流"),
        (_GROUNDING, "多智能体视觉信息传递",
         r"\b(?:(?:relays?|relay) inter[- ]agent messages with visual flow|"
         r"visual relay tokens)\b|智能体间视觉信息传递"),
        (_GROUNDING, "外部视觉取证",
         r"\b(?:(?:retrieve|retrieves|retrieving|retrieval of) (?:external |additional )?(?:visual evidence|image regions)|"
         r"(?:object detector|segmentation model).{0,45}(?:verif\w*|evidence)|"
         r"(?:visual evidence|image regions).{0,45}(?:grounding dino|sam2|object detector))\b|外部视觉证据|检索图像区域"),
        (_VERIFY, "生成后核验与修订",
         r"\b(?:post[- ]hoc (?:verification|revision|correction)|"
         r"(?:verify|verifies|verifying|check|checks) (?:the )?(?:generated answers?|generated captions?)|"
         r"(?:revise|revises|correct|corrects) (?:the )?(?:generated answers?|generated captions?))\b|生成后核验|修订生成回答"),
        (_VERIFY, "多智能体交叉核验",
         r"\b(?:cross[- ]modal multi[- ]agent collaboration|(?:multi[- ]agent|agents?)"
         r".{0,48}(?:debate|fact[- ]check\w*|verif\w*|cross[- ]check\w*))\b|多智能体交叉核验|多智能体辩论"),
        (_TRAINING, "偏好对齐与监督微调",
         r"\b(?:preference tuning|preference optimization|preference alignment|supervised fine[- ]tuning|"
         r"reinforcement learning from (?:human|ai) feedback)\b|偏好(?:对齐|优化|微调)|监督微调"),
        (_TRAINING, "数据构建与增强",
         r"\b(?:hallucination[- ]aware data augmentation|hallucination[- ]aware training data|"
         r"(?:construct|constructs|generate|generates) (?:a |the )?(?:training datasets?|preference datasets?|hard negatives?)|"
         r"counterfactual (?:training |preference )?(?:examples|pairs))\b|构造偏好数据|训练数据增强|生成困难负例"),
        (_DETECTION, "置信与拒答",
         r"\b(?:selective prediction|calibrated abstention|abstention calibration|"
         r"uncertainty[- ]based abstention|confidence calibration for hallucination|saliency[- ]guided rejection sampling|"
         r"coverage of a selective vlm system|(?:risk[- ]controlled|selective) (?:vlm|vision[- ]language model))\b|"
         r"选择性预测|不确定性拒答"),
        (_DETECTION, "探针与评分",
         r"\b(?:bayesian detection|bayesian (?:framework|detector).{0,65}hallucinat\w*|"
         r"instruction lens score|(?:object |visual )?hallucination detectors?|"
         r"put logit[- ]lens over visual attention.{0,45}\bdetect\b.{0,30}hallucinat\w*|"
         r"logit[- ]lens.{0,55}consistenc\w*|detect\w* hallucinated object tokens via logit[- ]lens|"
         r"(?:logit[- ]lens|probe|probes|probing).{0,55}(?:detect|detecting)\b.{0,22}hallucinat\w*|"
         r"(?:detect|detecting)\b.{0,25}hallucinat\w*.{0,30}(?:probe|logit[- ]lens|score)|"
         r"metric for quantifying token[- ]level hallucination)\b|幻觉探针|幻觉检测器"),
        (_ASSESSMENT, "基准与指标",
         r"\b(?:propos\w*|introduc\w*|present\w*|construct\w*|releas\w*)\s+"
         r"(?:(?:a|an|the|our|novel|new|first|comprehensive|object|visual|multimodal|hallucination[- ]specific)\s+)*"
         r"(?:benchmarks?|evaluation datasets?|evaluation metrics?)\b|"
         r"提出幻觉基准|构建幻觉评测集|幻觉评测指标"),
        (_ASSESSMENT, "成因与诊断",
         r"\b(?:(?:fine[- ]grained cross[- ]modal |(?:propos\w*|introduc\w*|develop\w*|us\w*) .{0,45})causal tracing|"
         r"causal diagnosis of risky mediators|"
         r"(?:probe|investigate|characterize|analy[sz]e)\b.{0,65}\b(?:hallucination mechanisms?|causes? of hallucinations?|"
         r"the (?:root )?cause|internal dynamics|the disconnect)|"
         r"investigate how different attention layers.{0,75}(?:process|encode).{0,60}visual inputs|"
         r"(?:trace|tracing)\b.{0,90}\b(?:textual (?:bias|override)|causes? of hallucinations?)|"
         r"identify\b.{0,30}\b(?:pathological shortcuts|root causes? of hallucination))\b|幻觉成因"),
    )
)

_SELECTIVE_VISION = re.compile(r"\b(?:coverage of a selective vlm system|risk[- ]controlled (?:vision[- ]language|vlm))\b")
_PHRASAL_BASELINE = re.compile(
    r"\b(?:we|our)\b.{0,45}\b(?:evaluate|compare)\b.{0,35}\b(?:against|with|to)\b|"
    r"\b(?:we use|we adopt|we follow)\s+(?:the (?:existing|original) )?(?:benchmark|dataset|metric)\b",
)


def survey_evidence(descriptions: Sequence[tuple[str, dict]]) -> dict | None:
    return next((evidence for text, evidence in descriptions if _SURVEY.search(text)), None)


def hallucination_matches(
    descriptions: list[tuple[str, dict]], *, topic: Sequence[tuple[str, dict]] = (),
) -> list[dict]:
    """Classify mechanisms from author-owned passages with separate source context."""
    if not descriptions:
        return []
    descriptions = [(text, evidence) for text, evidence in descriptions if not _PHRASAL_BASELINE.search(text)]
    scope_proof = next((evidence for text, evidence in descriptions
                        if (_VISUAL_SCOPE.search(text) and _HALLUCINATION.search(text)) or _SELECTIVE_VISION.search(text)), None)
    if scope_proof is None and any(_VISUAL_SCOPE.search(text) for text, _ in (*descriptions, *topic)):
        scope_proof = next((evidence for text, evidence in descriptions if _HALLUCINATION.search(text)), None)
        if scope_proof is None:
            scope_proof = next((evidence for text, evidence in topic if _HALLUCINATION_OBJECTIVE.search(text)), None)
    if scope_proof is None:
        return []
    if survey := survey_evidence(descriptions):
        return [{"path": [_ROOT, _ASSESSMENT, "综述"], "evidence": survey}]

    matches = []
    for path, pattern in _RULES:
        for text, evidence in descriptions:
            if pattern.search(text):
                matches.append({"path": list(path), "evidence": evidence})
                break
    if not matches:
        matches.append({"path": [_ROOT, _COARSE], "evidence": scope_proof})
    return matches
