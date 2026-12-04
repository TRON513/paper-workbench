import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { HypothesisStage } from "../app/workspace/hypothesis-timeline";

const question = "扩大机制范围，设计能区分因果解释的剪枝实验";
const evidence: {
  id: string; title: string; quote: string; version_id?: string; page?: number | null;
} = { id: "Ea123bc45d6", version_id: "version", title: "Attention Pruning", page: 4, quote: "Pruning is applied after decoder layer 2." };
const result = {
  brief: `比较逐层预算相同时的空间关系辨识（${evidence.id}）。`,
  coverage: { papers: 62, evidence_papers: 62, reviewed: 1, proposed: 2 },
  stop_reason: "completed",
  primary_card_id: "H1",
  cards: [{
    id: "H1", title: "联合证据分组", hypothesis: "保留相对位置证据可以稳定识别空间关系。",
    gap: "既有选择器未直接测试证据对。", mechanism: "两个线索联合支持空间条件。",
    prior_work: "最接近的方法在第 2 层打分。", predictions: ["空间关系题恢复。"],
    experiment: "预算匹配后定向替换与随机替换。",
    falsifier: "两种替换对空间题的恢复效果相同。", status: "ready_to_test", stop_reason: "ready_to_test",
    objections: [{ id: "O1", claim: "改善可能来自空间均匀性。", resolution: "固定空间分布。", evidence_ids: [evidence.id] }],
    rounds: [{ number: 1, status: "ready_to_test", summary: "补足对照。", query: "spatial coverage", evidence_ids: [evidence.id], revision: "增加空间覆盖匹配" }],
    evidence: [evidence],
  }],
};
const run = {
  id: "debate", question, mode: "deep", status: "completed", result,
  model_calls: 12, model_label: "GPT", progress: { total: 62, phases: ["brief"], latest_phase: "brief" },
};
const deepRun = {
  id: "survey", question: "剪枝综述", status: "completed", model_profile: "api",
  progress: { total: 62, completed: 62, failed: 0, reused: 62, scanned_pages: 1101, model_pages: 186 },
  result: { sections: [], topics: [], narrative_status: "generated" },
};

function mockWorkbench(status = "completed", outcome = result) {
  let current = { ...run, status, result: outcome };
  const mock = vi.fn<typeof fetch>().mockImplementation(async (input, options) => {
    const path = new URL(String(input)).pathname;
    if (path.endsWith("/capabilities")) {
      return Response.json({
        default_model_profile: "api", model: "GPT-6.1 Terra", hybrid_configured: false,
        models: [
          { id: "api", label: "GPT-6.1 Terra", kind: "api" },
          { id: "local", label: "Qwen", kind: "local" },
          { id: "api_sol", label: "GPT-6.2 Sol", kind: "api" },
          { id: "api_astra", label: "GPT-6.2 Astra", kind: "api" },
        ],
      });
    }
    if (path.endsWith("/hypothesis-runs/debate/resume")) {
      current = { ...current, status: "running" };
      return Response.json(current);
    }
    if (path.endsWith("/hypothesis-runs/debate/cancel")) {
      current = { ...current, status: "cancelled" };
      return Response.json(current);
    }
    if (path.endsWith("/hypothesis-runs/debate")) return Response.json(current);
    if (path.endsWith("/hypothesis-runs/debate-next")) return Response.json({
      ...current, id: "debate-next", status: "queued", result: null,
    });
    if (path.endsWith("/hypothesis-runs") && options?.method === "POST") {
      const body = JSON.parse(String(options.body));
      return body.parent_run_id ? Response.json({ ...current, id: "debate-next", status: "queued", result: null }) : Response.json(current);
    }
    if (path.endsWith("/hypothesis-runs")) return Response.json({ runs: [current] });
    if (path.endsWith("/deep-research/survey")) return Response.json(deepRun);
    if (path.endsWith("/deep-research")) return Response.json([deepRun]);
    if (path.endsWith("/paper-cards")) return Response.json({ items: [], total: 0 });
    if (path.endsWith("/papers")) return Response.json([{
      id: "version", paper_id: "paper", title: "剪枝论文", sha256: "abc", page_count: 6, searchable_pages: 6,
    }]);
    if (path.endsWith("/runs") || path.endsWith("/memories")) return Response.json([]);
    return Response.json([{ id: "project", name: "Prune" }]);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

describe("hypothesis research workspace", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
    window.history.replaceState(null, "", "/workspace/?project=project");
  });

  it("submits a full-library task and displays evidence and experiment controls", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = mockWorkbench();
    render(<WorkspacePage />);
    fireEvent.click(await screen.findByRole("link", { name: "研究假设" }));
    fireEvent.change(within(screen.getByRole("region", { name: "生成研究假设" })).getByLabelText("研究问题"), { target: { value: question } });
    fireEvent.change(screen.getByLabelText("辩论深度"), { target: { value: "deep" } });
    const launch = screen.getByRole("button", { name: "启动假设研究" });
    await waitFor(() => expect(launch).toBeEnabled());
    const modelSelect = screen.getByRole("combobox", { name: "分析模型" });
    expect(modelSelect).toHaveValue("api_sol");
    expect(within(modelSelect).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "请选择已配置的模型", "GPT-6.2 Sol", "GPT-6.2 Astra",
    ]);
    fireEvent.click(launch);
    const brief = await screen.findByRole("region", { name: "研究简报" });
    expect(within(brief).getByText("范围 62 篇")).toBeInTheDocument();
    expect(within(brief).getByRole("link", { name: "联合证据分组" })).toHaveAttribute("href", "#hypothesis-card-H1");
    expect(within(brief).getByRole("link", { name: "PDF 第 4 页" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/versions/version/pdf#page=4",
    );
    const card = screen.getByRole("article", { name: "联合证据分组" });
    expect(within(card).getByText("预算匹配后定向替换与随机替换。")).toBeInTheDocument();
    const evidencePanel = within(card).getByText("原页证据（1）").closest("details")!;
    fireEvent.click(within(evidencePanel).getByText("原页证据（1）"));
    expect(within(evidencePanel).getByRole("link", { name: "Attention Pruning · 第 4 页" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/versions/version/pdf#page=4",
    );
    expect(new URLSearchParams(window.location.search).get("hypothesis-run")).toBe("debate");
    const submission = fetchMock.mock.calls.find(([url, options]) => String(url).endsWith("/hypothesis-runs") && options?.method === "POST");
    expect(JSON.parse(String(submission?.[1]?.body))).toEqual({ question, mode: "deep", model_profile: "api_sol" });
    expect(submission?.[1]?.headers).toHaveProperty("Idempotency-Key");
  });

  it("uses frozen report scope and restores a paused task by its URL", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = mockWorkbench("paused");
    window.history.replaceState(null, "", "/workspace/?project=project&view=deep-research&deep-run=survey");
    const mounted = render(<WorkspacePage />);
    fireEvent.click(await screen.findByRole("button", { name: "从此报告生成研究假设" }));
    expect(await screen.findByText("论文范围 · 深度研究锁定的论文版本")).toBeInTheDocument();
    fireEvent.change(within(screen.getByRole("region", { name: "生成研究假设" })).getByLabelText("研究问题"), { target: { value: question } });
    fireEvent.click(screen.getByRole("button", { name: "启动假设研究" }));
    await screen.findByRole("button", { name: "继续" });
    const submission = fetchMock.mock.calls.find(([url, options]) => String(url).endsWith("/hypothesis-runs") && options?.method === "POST");
    expect(JSON.parse(String(submission?.[1]?.body))).toEqual({ question, mode: "standard", model_profile: "api_sol", source_run_id: "survey" });
    mounted.unmount();
    render(<WorkspacePage />);
    fireEvent.click(await screen.findByRole("button", { name: "继续" }));
    const task = screen.getByRole("region", { name: question });
    await waitFor(() => expect(within(task).getByRole("status")).toHaveTextContent("执行中"));
  });

  it("reconnects after a progress error and reveals the completed stages", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = mockWorkbench();
    const fallback = fetchMock.getMockImplementation()!;
    const start = 1796260800;
    const initial: HypothesisStage[] = [
      { phase: "corpus", status: "completed", summary: "初始索引已建立。" },
      { phase: "proposal:theory", status: "running", started_at: start },
      { phase: "proposal:empirical", status: "running", started_at: start + 1 },
    ];
    const next: HypothesisStage[] = [
      ...initial.map((step) => ({ ...step, status: "completed" as const })),
      { phase: "public:cross_domain:1", status: "completed", summary: "查到 2 篇跨领域论文。" },
      {
        phase: "H1:round-1:lookup-0", status: "completed", summary: "找到原页证据。",
        details: ["检索词 · spatial coverage"],
        sources: [
          { id: "local", title: "Attention Pruning", page: 4, pdf_path: "/api/v1/projects/project/versions/version/pdf#page=4" },
          { id: "public", title: "Coverage objective", source_kind: "public", source_url: "https://arxiv.org/pdf/2401.00001v2#page=3", page: 3 },
          { id: "external", title: "摘要来源", source_kind: "public", source_url: "https://example.com/abs/2401.00001" },
        ],
      },
      { phase: "H1:round-1:judge", status: "running", started_at: start + 3 },
    ];
    let reads = 0;
    fetchMock.mockImplementation(async (input, options) => {
      if (new URL(String(input)).pathname.endsWith("/hypothesis-runs/debate")) {
        const attempt = reads++;
        if (attempt === 1) return Response.json({ detail: "临时不可用" }, { status: 503 });
        const timeline = attempt === 0 ? initial : next;
        return Response.json({
          ...run, status: "running", result: null,
          progress: { ...run.progress, timeline },
        });
      }
      return fallback(input, options);
    });
    window.history.replaceState(null, "", "/workspace/?project=project&view=hypothesis&hypothesis-run=debate");
    render(<WorkspacePage />);

    const timeline = within(await screen.findByRole("region", { name: "研讨执行过程" }));
    expect(timeline.getByRole("status")).toHaveTextContent("正在执行 · 理论提案、实证提案");
    expect(screen.queryByRole("region", { name: "研究简报" })).not.toBeInTheDocument();
    expect(await screen.findByRole("alert", {}, { timeout: 3500 })).toHaveTextContent("正在自动重试");
    expect(timeline.getByRole("status")).toHaveTextContent("正在执行 · 理论提案、实证提案");
    await waitFor(() => expect(timeline.getByRole("status")).toHaveTextContent("第 1 轮 · 裁判审阅"), { timeout: 3500 });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(timeline.getByText("展开更早的 1 个步骤"));
    expect(timeline.getByText("初始索引已建立。")).toBeVisible();
    fireEvent.click(timeline.getByLabelText("查看H1 · 第 1 轮 · 检索库内证据的详情"));
    expect(timeline.getByText("检索词 · spatial coverage")).toBeVisible();
    expect(timeline.getByRole("link", { name: "Attention Pruning · 第 4 页" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/versions/version/pdf#page=4",
    );
    expect(timeline.getByRole("link", { name: "Coverage objective · 第 3 页" })).toHaveAttribute(
      "href", "https://arxiv.org/pdf/2401.00001v2#page=3",
    );
    expect(timeline.getByText("摘要来源")).toBeVisible();
    expect(timeline.queryByRole("link", { name: "摘要来源" })).not.toBeInTheDocument();
  }, 8000);

  it("prefills a follow-up and submits the chosen parent and card without a competing scope", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = mockWorkbench();
    window.history.replaceState(null, "", "/workspace/?project=project&view=hypothesis&hypothesis-run=debate&hypothesis-source=survey");
    render(<WorkspacePage />);
    const card = await screen.findByRole("article", { name: "联合证据分组" });
    fireEvent.click(within(card).getByRole("button", { name: "沿此假设继续" }));
    const start = screen.getByRole("region", { name: "生成研究假设" });
    const input = within(start).getByRole("textbox", { name: "研究问题" });
    expect(input).toHaveFocus();
    expect((input as HTMLTextAreaElement).value).toContain("联合证据分组");
    expect(within(start).getByText("论文范围 · 上轮研究锁定的论文版本")).toBeInTheDocument();
    fireEvent.change(within(start).getByRole("combobox", { name: "分析模型" }), { target: { value: "api_astra" } });
    fireEvent.click(within(start).getByRole("button", { name: "启动假设研究" }));
    await waitFor(() => expect(new URLSearchParams(window.location.search).get("hypothesis-run")).toBe("debate-next"));
    const submission = fetchMock.mock.calls.find(([url, options]) => String(url).endsWith("/hypothesis-runs") && options?.method === "POST");
    expect(JSON.parse(String(submission?.[1]?.body))).toEqual({
      question: expect.stringContaining("联合证据分组"), mode: "standard", model_profile: "api_astra",
      parent_run_id: "debate", parent_card_id: "H1",
    });
  });

  it("uses explicit public keywords and displays the search trail and transfer evidence", async () => {
    const publicEvidence = {
      id: "Paabbccddee", source_kind: "public", title: "Coverage in Sensor Placement", quote: "Published abstract.",
      source_url: "https://arxiv.org/abs/2401.00001", published: "2024-01-01T14:30:00Z",
      evidence_level: "abstract", lane: "cross_domain",
    };
    const outcome = {
      ...result,
      brief: `跨领域假设参考 [${publicEvidence.id}]。`,
      cards: result.cards.map((card) => ({
        ...card,
        evidence: [evidence, publicEvidence],
        transfer: {
          source_mechanism: "用覆盖价值部署传感器。", target_assumption: "视觉 Token 可以表示观测集合。",
          failure_boundary: "需要成对证据时加性假设可能失效。", prediction: "控制覆盖后比较关系题表现。",
          evidence_ids: [publicEvidence.id],
        },
      })),
      public_research: {
        topic: "visual token pruning",
        searches: [
          { lane: "recent", query: "visual token pruning", status: "empty", paper_count: 0 },
          { lane: "cross_domain", query: "sensor placement coverage", status: "completed", paper_count: 1 },
          { lane: "followup", query: "coverage objective", status: "unavailable", paper_count: 0 },
        ],
        papers: [publicEvidence],
      },
    };
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = mockWorkbench("completed", outcome);
    window.history.replaceState(null, "", "/workspace/?project=project&view=hypothesis");
    render(<WorkspacePage />);
    const form = await screen.findByRole("region", { name: "生成研究假设" });
    const option = within(form).getByRole("checkbox", { name: "检索公开文献" });
    expect(option).not.toBeChecked();
    expect(within(form).queryByLabelText("公开检索关键词")).not.toBeInTheDocument();
    fireEvent.change(within(form).getByLabelText("研究问题"), { target: { value: question } });
    fireEvent.click(option);
    const launch = within(form).getByRole("button", { name: "启动假设研究" });
    expect(launch).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("公开检索关键词"), { target: { value: " visual token pruning " } });
    await waitFor(() => expect(launch).toBeEnabled());
    fireEvent.click(launch);
    const publicTrail = await screen.findByRole("region", { name: "公开文献检索" });
    fireEvent.click(within(publicTrail).getByText("检索记录（3 次）"));
    expect(within(publicTrail).getByText("跨领域")).toBeInTheDocument();
    expect(within(publicTrail).getByText("sensor placement coverage")).toBeInTheDocument();
    expect(within(publicTrail).getByText("来源暂不可用")).toBeInTheDocument();
    fireEvent.click(within(publicTrail).getByText("公开证据（1 条）"));
    expect(within(publicTrail).getByText("2024-01-01")).toBeInTheDocument();
    const brief = screen.getByRole("region", { name: "研究简报" });
    expect(within(brief).getByRole("link", { name: "Coverage in Sensor Placement · 论文摘要" }))
      .toHaveAttribute("href", publicEvidence.source_url);
    const card = screen.getByRole("article", { name: "联合证据分组" });
    expect(within(card).getByRole("heading", { name: "跨领域机制迁移" })).toBeInTheDocument();
    expect(within(card).getByText("需要成对证据时加性假设可能失效。", { exact: false })).toBeInTheDocument();
    const submission = fetchMock.mock.calls.find(([url, options]) => String(url).endsWith("/hypothesis-runs") && options?.method === "POST");
    expect(JSON.parse(String(submission?.[1]?.body))).toEqual({
      question, public_topic: "visual token pruning", mode: "standard", model_profile: "api_sol",
    });
  });
});
