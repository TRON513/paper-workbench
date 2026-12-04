const configuredBase = process.env.NEXT_PUBLIC_API_BASE?.replace(/\/+$/, "");

export function apiBase(): string {
  if (configuredBase) return configuredBase;
  const host = window.location.hostname;
  return host === "localhost" || host === "127.0.0.1" ? "http://localhost:8000" : "";
}

export function projectPath(projectId: string): string {
  return "/api/v1/projects/" + encodeURIComponent(projectId);
}

export function versionPath(projectId: string, versionId: string): string {
  return projectPath(projectId) + "/versions/" + encodeURIComponent(versionId);
}

export function paperPath(projectId: string, paperId: string): string {
  return projectPath(projectId) + "/papers/" + encodeURIComponent(paperId);
}

export class ApiError extends Error {
  constructor(message: string, readonly code?: string, readonly status?: number) {
    super(message);
    this.name = "ApiError";
  }
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const base = apiBase();
  if (!base) throw new Error("配置 NEXT_PUBLIC_API_BASE 后即可连接工作台后端。");

  let response: Response;
  try {
    response = await fetch(base + path, { cache: "no-store", ...options });
  } catch (error) {
    if (error instanceof Error && error.name === "AbortError") throw error;
    throw new Error("无法连接工作台后端。请检查 API 地址和服务状态。");
  }
  if (response.status === 204) return undefined as T;
  if (response.ok) return response.json();
  const body = await response.json().catch(() => ({}));
  const detail = body.detail;
  const validation = Array.isArray(detail)
    ? detail.map((issue) => [issue.loc?.at(-1), issue.msg].filter(Boolean).join(" · ")).join(" / ")
    : null;
  const reasons: Record<number, string> = {
    404: "找不到请求的资源。",
    409: "记录已经更新或请求发生冲突。",
    413: "文件超出上传大小限制。",
    422: "请检查输入内容和格式。",
    503: "相关服务尚未配置或暂时不可用。",
  };
  const structured = detail && typeof detail === "object" && !Array.isArray(detail) ? detail : null;
  const message = typeof detail === "string" ? detail : String(structured?.message ?? "");
  const code = typeof structured?.code === "string" ? structured.code : undefined;
  throw new ApiError(
    [reasons[response.status] ?? "请求失败（HTTP " + response.status + "）。", validation || message].filter(Boolean).join(" "),
    code, response.status,
  );
}

export function jsonOptions(method: "POST" | "PATCH", body: unknown, extra?: Record<string, string>): RequestInit {
  return { method, headers: { "Content-Type": "application/json", ...extra }, body: JSON.stringify(body) };
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败，请重试。";
}

export type Project = { id: string; name: string };
export type ProjectDetails = Project & { paper_count: number; run_count: number; active_run_count: number };
export type ReadingStatus = "unread" | "reading" | "read";
export type PaperBibliography = {
  authors?: string[];
  year?: number | null;
  venue?: string | null;
  doi?: string | null;
  arxiv_id?: string | null;
  abstract?: string | null;
  bibtex_key?: string | null;
  source_url?: string | null;
};
export type PaperOrganizing = PaperBibliography & {
  paper_id: string;
  title?: string;
  tags: string[];
  reading_status: ReadingStatus;
};
export type PaperVersion = PaperBibliography & {
  id: string;
  paper_id: string;
  title: string;
  sha256: string;
  page_count: number;
  searchable_pages: number;
  tags?: string[];
  reading_status?: ReadingStatus;
  zotero_sources?: Array<{
    item_key: string;
    attachment_key: string;
    server_id: string;
    item_version: number;
    attachment_version: number;
  }>;
};
export type PaperImportPreview = {
  status: "new_paper" | "same_pdf" | "new_version" | "conflict";
  title: string;
  matches: { paper_id: string; title: string; reasons: string[] }[];
  preview_token?: string | null;
};
export type ModelProfileId = "local" | "api" | "api_sol" | "api_astra";
export type ModelProfile = { id: ModelProfileId; label: string; kind: "local" | "api" };
export type Capabilities = {
  model: string | null;
  hybrid_configured: boolean;
  models?: ModelProfile[];
  default_model_profile?: ModelProfileId | null;
};
export type Mode = "offline" | "model";
export type Retrieval = "keyword" | "hybrid";
export type Skill = "paper_review" | "vlm_token_pruning" | "paper_discussion" | "field_survey" | "citation_audit" | "experiment_plan";
export const skills: Record<Skill, string> = {
  paper_review: "通用论文研读",
  vlm_token_pruning: "视觉 Token 剪枝对比",
  paper_discussion: "多论文讨论",
  field_survey: "领域综述",
  citation_audit: "证据审计",
  experiment_plan: "实验方案",
};
export type RunStatus = "queued" | "running" | "awaiting_review" | "completed" | "failed" | "cancelled";

export const runStatuses: Record<RunStatus, string> = {
  queued: "排队中",
  running: "执行中",
  awaiting_review: "待复核",
  completed: "已确认",
  failed: "运行失败",
  cancelled: "已取消",
};

export type RunSummary = { id: string; status: RunStatus; created_at: number; question: string; skill?: Skill };
export type Usage = { tool_calls: number; model_calls: number; input_tokens: number; output_tokens: number };
export type Run = Omit<RunSummary, "question"> & {
  request: {
    question: string;
    version_ids: string[];
    mode: Mode;
    model_profile?: ModelProfileId | null;
    retrieval: Retrieval;
    skill: Skill;
  };
  model_label: string;
  generation: number;
  report_revision?: number | null;
  error: string | null;
  usage: Usage;
  steps: Array<{
    step_id: string;
    kind: "collect" | "compare" | "audit" | "verify";
    version_id: string | null;
    status: "pending" | "running" | "completed";
    attempts: number;
  }>;
};
export type Trace = { seq: number; type: string; created_at: number; payload: Record<string, unknown> };

export const fieldLabels = {
  research_question: "研究问题",
  method: "研究方法",
  dataset: "数据与实验",
  result: "主要结果",
  limitations: "局限性",
  resources: "代码与数据资源",
  claim_evidence: "待查主张的原文",
  backbone: "模型与权重",
  benchmark: "数据集与划分",
  budget: "视觉 Token 预算",
  pruning_boundary: "裁剪位置",
  accuracy: "精度指标",
  latency: "时延与加速",
  latency_scope: "时延测量边界",
  hardware: "硬件",
  batch_size: "Batch Size",
  attention_backend: "注意力后端",
  initial_tokens: "初始视觉 Token",
  budget_denominator: "Token 预算分母",
  accuracy_metric: "精度统计指标",
  latency_metric: "时延统计指标",
  baseline: "对照基线",
} as const;

export const budgetKinds = {
  final_count: "最终保留数",
  cross_layer_average: "跨层平均数",
  pruned_fraction: "裁剪比例",
  retained_fraction: "保留比例",
} as const;

export const latencyScopes = {
  prefill: "预填充（Prefill）",
  decode: "解码（Decode）",
  end_to_end: "端到端",
  vision_encoder: "视觉编码器",
} as const;

export const missingReasons: Record<string, string> = {
  not_found_in_retrieved_pages: "检索的页面中未找到",
  tool_budget_exhausted: "工具调用预算已耗尽",
  model_budget_exhausted: "模型调用预算已耗尽",
  removed_by_review: "人工复核时移除",
};

export type FieldId = keyof typeof fieldLabels;
export type Evidence = { id: string; version_id: string; page: number; quote: string; pdf_path: string };
export type Cell = { status: "missing"; reason: string } | {
  status: "located" | "confirmed";
  value: string;
  evidence: Evidence;
  budget_kind: keyof typeof budgetKinds | null;
  latency_scope: keyof typeof latencyScopes | null;
};
export type ReviewEdit = {
  version_id: string;
  field_id: FieldId;
  observation: {
    field_id: FieldId;
    value: string;
    page: number;
    quote: string;
    budget_kind: keyof typeof budgetKinds | null;
    latency_scope: keyof typeof latencyScopes | null;
  } | null;
};
export type ReportPaper = { version: PaperVersion; fields: Partial<Record<FieldId, Cell>> };
export type Comparison = {
  metric: "budget" | "accuracy" | "latency";
  left: string;
  right: string;
  alignment: "different_conditions" | "comparable" | "insufficient_evidence";
  blockers: string[];
  evidence_ids: string[];
};
export type ResearchBrief = {
  kind: "paper_discussion" | "field_survey" | "citation_audit" | "experiment_plan";
  coverage: { total: number; with_evidence: number };
  engine?: "langgraph" | "python";
  synthesis_status?: "complete" | "partial" | "evidence_only";
  synthesis_batches?: { total: number; with_synthesis: number };
  narrative?: {
    status: "generated" | "partial" | "unavailable" | "offline";
    sections: Array<{
      kind: "overview" | "research_threads" | "evidence_gaps" | "next_steps";
      title: string;
      paragraphs: Array<{ text: string; evidence_ids: string[] }>;
    }>;
  };
  evidence_coverage?: {
    with_method: number;
    represented: number;
    synthesized: number;
    unrepresented_version_ids: string[];
  };
  sections: Array<{
    kind: string;
    title: string;
    items: Array<{ text: string; evidence_ids: string[]; label?: string; origin?: "extractive" | "synthesis" }>;
  }>;
  stages: Array<{ role: string; status: string }>;
  gaps: string[];
  comparison_checks?: Comparison[];
};

export type VerificationSummary = {
  status: "passed" | "partial";
  pdfs_checked?: number;
  pages_checked?: number;
  fields_checked: number;
  fields_rejected: number;
  claims_checked: number;
  claims_rejected: number;
  issues: Array<{
    code: string;
    version_id?: string;
    field_id?: FieldId;
    section?: string;
    item_index?: number;
  }>;
  semantic_review_required: boolean;
};

export type Report = {
  revision: number;
  review_state: "draft" | "confirmed";
  review_note?: string;
  parent_revision?: number;
  follow_up?: { note: string; scope: { version_ids: string[]; fields: FieldId[] } };
  papers: ReportPaper[];
  research?: ResearchBrief;
  verification?: VerificationSummary;
  comparisons: Comparison[];
};
export type Memory = { id: string; text: string; state: "candidate" | "confirmed" | "revoked"; updated_at: number };
