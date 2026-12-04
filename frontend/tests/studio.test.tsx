import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import type { Capabilities, ReportPaper } from "../app/workspace/api";

class TestEventSource extends EventTarget {
  close() {}
}

const versions = [
  { id: "v2", paper_id: "a", title: "Paper A, new", sha256: "bbb" },
  { id: "v1", paper_id: "a", title: "Paper A, old", sha256: "aaa" },
  { id: "v3", paper_id: "b", title: "Paper B", sha256: "ccc" },
].map((paper) => ({ page_count: 2, searchable_pages: 2, ...paper }));

describe("research studio", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
    vi.stubGlobal("EventSource", TestEventSource);
    window.history.replaceState(null, "", "/workspace/?project=project");
  });

  function projectRequests(capabilities: Capabilities = { model: null, hybrid_configured: false }, papers = versions) {
    return vi.fn<typeof fetch>().mockImplementation(async (input, options) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/capabilities")) return Response.json(capabilities);
      if (path.endsWith("/papers")) return Response.json(papers);
      if (path.endsWith("/runs") && options?.method === "POST") {
        return Response.json({ id: "run", status: "queued", created_at: 0 });
      }
      if (path.endsWith("/runs/run")) {
        return Response.json({
          id: "run", status: "queued", request: { question: "Saved result", skill: "field_survey" },
          model_label: "offline", usage: { tool_calls: 0, model_calls: 0 }, steps: [],
        });
      }
      if (path.endsWith("/runs") || path.endsWith("/memories")) return Response.json([]);
      return Response.json([{ id: "project", name: "测试研究" }]);
    });
  }

  it("launches corpus survey from the catalog with newest versions per paper", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const added = Array.from({ length: 62 }, (_, index) => ({ ...versions[0], paper_id: "extra-" + index, id: "x" + index }));
    const fetchMock = projectRequests(undefined, [...versions, ...added]);
    vi.stubGlobal("fetch", fetchMock);
    render(<WorkspacePage />);
    expect(await screen.findByRole("heading", { name: "科研工作室" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^证据审计/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^实验方案/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^视觉 Token 剪枝对比/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^通用论文研读/ })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: /^领域综述/ }));
    expect(screen.getByLabelText("综述范围")).toHaveValue("latest");
    expect(await screen.findByRole("option", { name: "项目全部论文（各取最新版本，共 64 篇）" })).toBeInTheDocument();
    const launch = screen.getByRole("button", { name: "生成综述" });
    await waitFor(() => expect(launch).toBeEnabled());
    fireEvent.click(launch);
    await waitFor(() => {
      const submission = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
      expect(JSON.parse(String(submission?.[1]?.body))).toMatchObject({
        skill: "field_survey", version_ids: ["v2", "v3", ...added.map((paper) => paper.id)], mode: "offline",
      });
    });
    expect(await screen.findByText("Saved result")).toBeInTheDocument();
  });

  it("reopens a survey from the library with only the selected versions", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const extra = { ...versions[0], id: "v4", paper_id: "c", title: "Paper C" };
    const fetchMock = projectRequests(undefined, [...versions, extra]);
    vi.stubGlobal("fetch", fetchMock);
    render(<WorkspacePage />);
    fireEvent.click(await screen.findByRole("button", { name: /^领域综述/ }));
    expect(screen.getByLabelText("综述范围")).toHaveValue("latest");
    const nav = screen.getByRole("navigation", { name: "工作台导航" });
    fireEvent.click(within(nav).getByRole("link", { name: "文献库" }));
    const launch = screen.getByRole("button", { name: "研究已选论文" });
    await waitFor(() => expect(launch).toBeEnabled());
    fireEvent.click(launch);
    expect(screen.getByLabelText("综述范围")).toHaveValue("selected");
    fireEvent.click(screen.getByRole("button", { name: "生成综述" }));
    await waitFor(() => {
      const submission = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
      expect(JSON.parse(String(submission?.[1]?.body))).toMatchObject({ version_ids: ["v2", "v3"] });
    });
  });

  it("uses GPT by default and pins its profile in the request", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = projectRequests({
      model: "Qwen3", hybrid_configured: false, default_model_profile: "api",
      models: [
        { id: "local", kind: "local", label: "Qwen3" },
        { id: "api", kind: "api", label: "GPT" },
      ],
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<WorkspacePage />);
    const mode = await screen.findByRole("combobox", { name: "执行模式" });
    await waitFor(() => expect(mode).toHaveValue("api"));
    expect(screen.getByRole("option", { name: "本地 · Qwen3" })).toBeInTheDocument();
    const launch = screen.getByRole("button", { name: "开始精读" });
    await waitFor(() => expect(launch).toBeEnabled());
    expect(mode).toHaveAccessibleDescription("远程模型会处理问题及取证所需的论文摘录。");
    fireEvent.click(launch);
    await waitFor(() => {
      const submission = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
      expect(JSON.parse(String(submission?.[1]?.body))).toMatchObject({ mode: "model", model_profile: "api" });
    });
  });

  it("opens the legacy full-text question anchor", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    window.history.replaceState(null, "", "/workspace/?project=project#rag-title");
    vi.stubGlobal("fetch", projectRequests());
    render(<WorkspacePage />);
    expect(await screen.findByRole("heading", { name: "论文全文问答" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "开始精读" })).toBeNull();
  });

  it("connects a research finding to its exact PDF quote and opened version", async () => {
    const { ResearchBrief } = await import("../app/workspace/research-brief");
    const paper: ReportPaper = {
      version: versions[0],
      fields: { method: {
        status: "located", value: "Token reduction", budget_kind: null, latency_scope: null,
        evidence: { id: "cite-1", version_id: "v2", page: 2, quote: "Token reduction precedes visual decoding.", pdf_path: "" },
      } },
    };
    render(<ResearchBrief projectId="project" papers={[paper, { version: versions[2], fields: {} }]} brief={{
      kind: "paper_discussion", engine: "langgraph", coverage: { total: 2, with_evidence: 1 },
      synthesis_status: "partial",
      synthesis_batches: { total: 2, with_synthesis: 1 },
      stages: [{ role: "evidence_auditor", status: "completed" }],
      sections: [{ kind: "methods", title: "方法线索", items: [{ text: "A mechanism worth comparing.", evidence_ids: ["cite-1"] }] }],
      gaps: ["缺少关键实验参数"],
    }} />);
    expect(screen.getByText("A mechanism worth comparing.")).toBeInTheDocument();
    expect(screen.getByText("运行过程", { exact: true })).toBeInTheDocument();
    expect(screen.getByText("部分综合 · 其余为原文摘录")).toBeInTheDocument();
    expect(screen.getByText(/1 \/ 2 批生成综合/)).toBeInTheDocument();
    const citations = screen.getByRole("list", { name: "报告原文引用" });
    expect(within(citations).getByText(paper.fields.method?.status === "located" ? paper.fields.method.evidence.quote : "")).toBeInTheDocument();
    expect(within(citations).getByRole("link", { name: "PDF 第 2 页 ↗" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/versions/v2/pdf#page=2",
    );
    expect(screen.getByRole("link", { name: "定位到报告证据 1" })).toHaveAttribute("href", "#" + within(citations).getByRole("listitem").id);
    const directory = screen.getByRole("region", { name: "逐篇证据目录（2 篇）" });
    expect(within(directory).getByText("Paper B")).toBeInTheDocument();
    expect(within(directory).getByText("无可用证据")).toBeInTheDocument();
    const includedPaper = within(directory).getByText(paper.version.title).closest("details")!;
    includedPaper.open = true;
    expect(within(directory).getByRole("link", { name: "PDF 第 2 页 ↗" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/versions/v2/pdf#page=2",
    );
  });

  it("puts cited narrative paragraphs first and opens the collapsed appendix when a citation is clicked", async () => {
    const { ResearchBrief } = await import("../app/workspace/research-brief");
    const paper: ReportPaper = {
      version: versions[0],
      fields: { method: {
        status: "located", value: "Token reduction", budget_kind: null, latency_scope: null,
        evidence: { id: "cite-1", version_id: "v2", page: 2, quote: "Token reduction precedes visual decoding.", pdf_path: "" },
      } },
    };
    render(<ResearchBrief projectId="project" papers={[paper]} brief={{
      kind: "field_survey", coverage: { total: 1, with_evidence: 1 }, stages: [], gaps: [],
      synthesis_status: "evidence_only",
      synthesis_batches: { total: 1, with_synthesis: 0 },
      evidence_coverage: { with_method: 1, represented: 1, synthesized: 0, unrepresented_version_ids: [] },
      sections: [{ kind: "methods", title: "方法证据", items: [{
        text: "Token reduction precedes visual decoding.", origin: "extractive", evidence_ids: ["cite-1"],
      }] }],
      narrative: { status: "generated", sections: [{
        kind: "overview", title: "总体发现", paragraphs: [{
          text: "已有方法在视觉解码前先压缩视觉令牌。", evidence_ids: ["cite-1"],
        }],
      }] },
    }} />);
    const narrative = screen.getByRole("article", { name: "综述正文" });
    expect(within(narrative).getByText("已有方法在视觉解码前先压缩视觉令牌。")).toBeVisible();
    const appendix = screen.getByText("证据附录").closest("details")!;
    expect(narrative.compareDocumentPosition(appendix) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(appendix.open).toBe(false);
    const citation = within(narrative).getByRole("link", { name: "定位到报告证据 1" });
    fireEvent.click(citation);
    expect(appendix.open).toBe(true);
    const sources = within(appendix).getByRole("list", { name: "报告原文引用" });
    expect(within(appendix).getByText(/方法证据覆盖 1 篇 · 报告引用 1 篇/)).toBeVisible();
    expect(within(appendix).queryByText(/仅原文证据|批生成综合|综合引用/)).toBeNull();
    expect(citation.getAttribute("href")).toBe("#" + within(sources).getByRole("listitem").id);
    expect(within(sources).getByRole("link", { name: "PDF 第 2 页 ↗" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/versions/v2/pdf#page=2",
    );
  });

  it("prepares the original question and original versions when regenerating a historical survey", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    window.history.replaceState(null, "", "/workspace/?project=project&view=results&run=run");
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/capabilities")) return Response.json({ model: null });
      if (path.endsWith("/papers")) return Response.json(versions);
      if (path.endsWith("/runs/run/report")) return Response.json({
        revision: 1, review_state: "draft", papers: [{ version: versions[1], fields: {} }], comparisons: [],
        research: { kind: "field_survey", coverage: { total: 1, with_evidence: 0 }, sections: [], stages: [], gaps: [] },
      });
      if (path.endsWith("/runs/run")) return Response.json({
        id: "run", status: "awaiting_review", report_revision: 1, generation: 1,
        request: { question: "原始综述问题", mode: "offline", skill: "field_survey" },
        model_label: "offline", usage: { tool_calls: 0, model_calls: 0 }, steps: [],
      });
      if (path.endsWith("/runs") || path.endsWith("/memories") || path.endsWith("/revisions")) return Response.json([]);
      return Response.json([{ id: "project", name: "测试研究" }]);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<WorkspacePage />);
    expect(await screen.findByText(/历史综述包含证据附录/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "用相同论文重新生成" }));
    expect(await screen.findByRole("textbox", { name: "研究问题" })).toHaveValue("原始综述问题");
    expect(screen.getByRole("combobox", { name: "综述范围" })).toHaveValue("selected");
    expect(screen.getByRole("button", { name: "移除 Paper A, old aaa" })).toBeVisible();
    expect(fetchMock.mock.calls.some(([, options]) => options?.method === "POST")).toBe(false);
  });

  it("shows the persisted PDF verification summary and its rejected citation reason", async () => {
    const { RunPanel } = await import("../app/workspace/run-panel");
    vi.stubGlobal("fetch", vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/revisions")) return Response.json([]);
      if (path.endsWith("/report")) return Response.json({
        revision: 1, review_state: "draft", papers: [{ version: versions[0], fields: {} }], comparisons: [],
        verification: {
          status: "partial", pdfs_checked: 1, pages_checked: 2,
          fields_checked: 5, fields_rejected: 1, claims_checked: 3, claims_rejected: 1,
          semantic_review_required: true,
          issues: [{ code: "field_proof_mismatch", version_id: versions[0].id, field_id: "method" }],
        },
      });
      return Response.json({
        id: "run", status: "awaiting_review", report_revision: 1, generation: 1,
        request: { question: "Check reports", mode: "offline", skill: "paper_review", retrieval: "keyword" },
        model_label: "offline", usage: { tool_calls: 0, model_calls: 0 },
        steps: [{ step_id: "verify", kind: "verify", status: "completed" }],
      });
    }));
    render(<RunPanel projectId="project" runId="run" versions={versions} onStatus={() => undefined} />);
    const verification = await screen.findByRole("region", { name: "草稿发布前的 PDF 引用校验" });
    expect(within(verification).getByText("检查 5 个证据字段、3 个研究条目 · 排除 1 个字段、1 个条目")).toBeInTheDocument();
    expect(within(verification).getByText("核验 1 份 PDF、2 个引用页。")).toBeInTheDocument();
    expect(within(verification).getByText("请结合原文复核研究解读。")).toBeInTheDocument();
    expect(within(verification).getByText("Paper A, new · 研究方法 · 字段摘录与 PDF 原文不一致")).toBeInTheDocument();
    expect(screen.getByText("校验 PDF 原文引用")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "下载 Markdown 草稿" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/runs/run/export/md?revision=1&draft=true",
    );
    expect(screen.queryByRole("link", { name: "下载 YAML" })).toBeNull();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
});
