from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    kind: str
    title: str
    fields: tuple[str, ...]
    minimum_papers: int = 1


@dataclass(frozen=True)
class ResearchSkill:
    title: str
    focus: str
    sections: tuple[Section, ...]
    inputs_needed: tuple[str, ...] = ()


_BENCHMARK = ("dataset", "benchmark", "backbone", "baseline", "hardware", "batch_size", "attention_backend")
_RESULTS = ("result", "accuracy", "latency", "accuracy_metric", "latency_metric", "latency_scope")
_METHOD = ("method", "pruning_boundary", "budget", "budget_denominator", "initial_tokens")
_SCOPE = ("research_question",)
_LIMITATIONS = ("limitations", "latency_scope", "budget_denominator", "hardware", "batch_size")


RESEARCH_SKILLS: dict[str, ResearchSkill] = {
    "paper_discussion": ResearchSkill(
        "论文讨论",
        "Explain the selected papers' contributions, then identify shared observations and differences with one source for each paper discussed.",
        (
            Section("research_question", "研究动机", _SCOPE),
            Section("methods", "方法与机制", _METHOD),
            Section("results", "实验与结果", _RESULTS + _BENCHMARK),
            Section("consensus", "共识", _SCOPE + _METHOD + _RESULTS, minimum_papers=2),
            Section("differences", "分歧与可比性", _METHOD + _RESULTS + _BENCHMARK + _LIMITATIONS, minimum_papers=2),
            Section("limitations", "局限与测量条件", _LIMITATIONS),
        ),
    ),
    "field_survey": ResearchSkill(
        "领域调研",
        "Group similar methods by mechanism under brief thematic labels and synthesize each group with one source for each paper discussed. Include distinct single-paper approaches where relevant.",
        (
            Section("approaches", "研究路线与方法", _SCOPE + _METHOD),
            Section("benchmarks", "数据集与对照配置", _BENCHMARK),
            Section("findings", "各论文报告的结果", _RESULTS),
            Section("limitations", "局限与测量条件", _LIMITATIONS),
        ),
        ("覆盖范围为本次选择的论文。",),
    ),
    "citation_audit": ResearchSkill(
        "引文审计",
        "Find excerpts directly applicable to the claim in the question. Keep reported observations and potential scope constraints separate.",
        (
            Section("supporting_evidence", "与主张相关的原文", ("claim_evidence",) + _SCOPE + _METHOD + _RESULTS),
            Section("caveats", "适用条件与反证线索", _LIMITATIONS + _BENCHMARK),
        ),
        ("相互矛盾的措辞需要结合完整实验设置人工判断。",),
    ),
    "experiment_plan": ResearchSkill(
        "实验方案",
        "Find source-backed options for method controls, datasets, baselines, evaluation metrics and reproducibility conditions.",
        (
            Section("protocol", "方法与对照候选", _SCOPE + _METHOD + ("baseline", "backbone")),
            Section("metrics", "数据集与评估指标候选", ("dataset", "benchmark") + _RESULTS),
            Section("conditions", "复现配置与资源", _LIMITATIONS + ("attention_backend", "resources")),
        ),
        ("待确认任务目标、目标模型与版本、可用数据、计算资源和预算。",),
    ),
}
