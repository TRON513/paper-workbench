from __future__ import annotations

import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

FieldId = Literal[
    "backbone", "benchmark", "budget", "pruning_boundary", "accuracy", "latency", "latency_scope",
    "hardware", "batch_size", "attention_backend", "initial_tokens", "budget_denominator", "accuracy_metric",
    "latency_metric", "baseline",
    "research_question", "method", "dataset", "result", "limitations", "resources", "claim_evidence",
]
BudgetKind = Literal["final_count", "cross_layer_average", "pruned_fraction", "retained_fraction"]
Scope = Literal["prefill", "decode", "end_to_end", "vision_encoder"]
ResearchSkill = Literal["paper_discussion", "field_survey", "citation_audit", "experiment_plan"]
Skill = Literal["vlm_token_pruning", "paper_review", "paper_discussion", "field_survey", "citation_audit", "experiment_plan"]
RESEARCH_SKILLS = frozenset(("paper_discussion", "field_survey", "citation_audit", "experiment_plan"))
PAPER_LIMITS: dict[Skill, tuple[int, int]] = {
    "vlm_token_pruning": (1, 4), "paper_review": (1, 4), "paper_discussion": (2, 12),
    "field_survey": (1, 64), "citation_audit": (1, 12), "experiment_plan": (1, 12),
}
ModelMode = Literal["offline", "model"]
ModelProfile = Literal["local", "api", "api_sol", "api_astra"]
ReadingStatus = Literal["unread", "reading", "read"]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Quote = Annotated[str, StringConstraints(strip_whitespace=True, min_length=12, max_length=640)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1600)]

FIELD_GUIDES: dict[FieldId, tuple[str, str]] = {
    "backbone": ("模型与权重", "backbone LLaVA Qwen checkpoint model architecture"),
    "benchmark": ("数据集与划分", "benchmark dataset split POPE MME TextVQA validation"),
    "budget": ("视觉 Token 预算", "visual tokens retained pruning ratio average layer final budget"),
    "pruning_boundary": ("裁剪位置", "prune layer attention decoder layer index visual tokens"),
    "accuracy": ("精度指标", "accuracy benchmark performance baseline score Table"),
    "latency": ("时延与加速", "latency milliseconds seconds speedup runtime wall clock ms"),
    "latency_scope": ("时延测量边界", "prefill decode end-to-end generation measurement time"),
    "hardware": ("硬件", "NVIDIA A100 H100 A6000 RTX V100 GPU hardware"),
    "batch_size": ("Batch Size", "batch size batchsize throughput batch inference"),
    "attention_backend": ("注意力后端", "FlashAttention SDPA eager attention backend"),
    "initial_tokens": ("初始视觉 Token", "initial original visual tokens unpruned 576"),
    "budget_denominator": ("Token 预算分母", "average number input layers ratio denominator original tokens"),
    "accuracy_metric": ("精度统计指标", "accuracy metric exact match score F1 calculation"),
    "latency_metric": ("时延统计指标", "latency average median p95 TTFT time first token"),
    "baseline": ("对照基线", "relative to vanilla baseline unpruned comparison"),
}

PAPER_GUIDES: dict[FieldId, tuple[str, str]] = {
    "research_question": ("研究问题", "research question challenge bottleneck motivation abstract introduction"),
    "method": ("研究方法", "propose introduce method approach framework model architecture"),
    "dataset": ("数据与实验", "benchmark dataset evaluation evaluated test set experiments"),
    "result": ("主要结果", "results comparison achieve improves reduction experimental accuracy"),
    "limitations": ("局限性", "limitations drawback future work remains fails limited"),
    "resources": ("代码与数据资源", "github code public repository project page available dataset"),
}
CLAIM_GUIDE: dict[FieldId, tuple[str, str]] = {"claim_evidence": ("与待查主张相关的原文", "")}


def guides_for(skill: Skill) -> dict[FieldId, tuple[str, str]]:
    if skill == "vlm_token_pruning":
        return FIELD_GUIDES
    guides = PAPER_GUIDES | CLAIM_GUIDE if skill in {"citation_audit", "paper_discussion"} else PAPER_GUIDES
    if skill in {"citation_audit", "experiment_plan"}:
        guides = guides | {field: FIELD_GUIDES[field] for field in ("hardware", "latency_scope", "latency_metric", "baseline", "batch_size")}
    if skill in {"paper_discussion", "field_survey", "experiment_plan"}:
        guides = guides | FIELD_GUIDES
    return guides


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Budget(StrictModel):
    max_tool_calls: int = Field(default=48, ge=1, le=384)
    max_model_calls: int = Field(default=30, ge=1, le=64)
    max_followups_per_paper: int = Field(default=2, ge=0, le=3)


class RunRequest(StrictModel):
    question: Question
    version_ids: list[UUID] = Field(min_length=1, max_length=64)
    skill: Skill = "paper_review"
    mode: ModelMode = "offline"
    model_profile: ModelProfile | None = None
    retrieval: Literal["keyword", "hybrid"] = "keyword"
    budget: Budget = Field(default_factory=Budget)

    @field_validator("version_ids")
    @classmethod
    def distinct_versions(cls, versions: list[UUID]) -> list[UUID]:
        if len(versions) != len(set(versions)):
            raise ValueError("Each paper version may be selected once.")
        return versions

    @model_validator(mode="after")
    def check_skill_scope(self):
        minimum, maximum = PAPER_LIMITS[self.skill]
        if not minimum <= len(self.version_ids) <= maximum:
            raise ValueError(f"{self.skill} requires {minimum}–{maximum} selected PDF versions.")
        if self.skill in RESEARCH_SKILLS:
            defaults = {"max_tool_calls": 96, "max_model_calls": 3}
            if self.skill == "field_survey":
                defaults = {
                    "max_tool_calls": max(96, 6 * len(self.version_ids)),
                    "max_model_calls": 2,
                }
            self.budget = Budget(**(defaults | self.budget.model_dump(exclude_unset=True)))
        return self


class Observation(StrictModel):
    field_id: FieldId
    value: ShortText
    page: int = Field(ge=1)
    quote: Quote
    budget_kind: BudgetKind | None = None
    latency_scope: Scope | None = None

    @field_validator("value", "quote")
    @classmethod
    def normalize_pdf_text(cls, value: str) -> str:
        return normalize_text(value)


class ExcerptObservation(StrictModel):
    field_id: FieldId
    excerpt_id: Annotated[str, StringConstraints(pattern=r"^p[0-9]+-[a-f0-9]{12}$")]
    value: ShortText | None = None
    budget_kind: BudgetKind | None = None
    latency_scope: Scope | None = None


class Findings(StrictModel):
    observations: list[ExcerptObservation | Observation] = Field(max_length=len(FIELD_GUIDES))


class Edit(StrictModel):
    version_id: UUID
    field_id: FieldId
    observation: Observation | None = None


class FollowUpScope(StrictModel):
    version_ids: list[UUID] = Field(default_factory=list, max_length=64)
    fields: list[FieldId] = Field(default_factory=list, max_length=16)


class ReviewRequest(StrictModel):
    expected_revision: int = Field(ge=1)
    decision: Literal["confirm", "follow_up"] = "confirm"
    edits: list[Edit] = Field(default_factory=list, max_length=40)
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    follow_up_scope: FollowUpScope | None = None

    @model_validator(mode="after")
    def check_follow_up_scope(self):
        if self.follow_up_scope is not None and self.decision != "follow_up":
            raise ValueError("A follow-up scope belongs to a follow-up request.")
        return self

    @field_validator("edits")
    @classmethod
    def distinct_edits(cls, edits: list[Edit]) -> list[Edit]:
        keys = [(edit.version_id, edit.field_id) for edit in edits]
        if len(keys) != len(set(keys)):
            raise ValueError("A field can only be edited once per revision.")
        return edits


class MemoryInput(StrictModel):
    text: ShortText


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()
