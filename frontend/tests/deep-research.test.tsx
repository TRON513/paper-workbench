import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const question = "按机制分类并分析各自实验设置";
const version = {
  id: "version", paper_id: "paper", title: "Visual Token Pruning", sha256: "abc",
  page_count: 6, searchable_pages: 6,
};
const source = {
  page: 3, quote: "Compute scores at layer 2.",
  pdf_path: "/api/v1/projects/project/versions/version/pdf#page=3",
};
const card = {
  id: "card", version_id: "version", paper_id: "paper", title: version.title, status: "generated",
  fields: [{ field: "method", text: "在第二层进行视觉 Token 评分。", evidence: [source], status: "model_draft" }],
  topics: ["视觉 Token 剪枝"], scanned_pages: 6, model_pages: [3],
};
const completedBody = "采用逐层评分决定保留的视觉 Token，实验可在统一保留率下比较不同的评分策略。";
const overview = {
  id: "task", question, status: "queued", model_profile: "local",
  progress: { total: 2, completed: 0, failed: 0, reused: 0, scanned_pages: 0, model_pages: 0 },
};
type TestTask = typeof overview & { result?: unknown; title?: string; archived_at?: number | null };

describe("deep research workspace", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
    window.history.replaceState(null, "", "/workspace/?project=project");
  });

  function requests(detail: TestTask = overview, otherRecords: TestTask[] = []) {
    let run = detail;
    let archivedAndOther = otherRecords;
    let runDeleted = false;
    return vi.fn<typeof fetch>().mockImplementation(async (input, options) => {
      const url = new URL(String(input));
      const path = url.pathname;
      if (path.endsWith("/capabilities")) return Response.json({
        model: "Qwen3", hybrid_configured: false, default_model_profile: "api",
        models: [{ id: "local", kind: "local", label: "Qwen3" }, { id: "api", kind: "api", label: "GPT" }],
      });
      if (path.endsWith("/deep-research/task/papers")) return Response.json({ items: [{
        version_id: "missing", title: "Scanned PDF", page_count: 10, status: "failed", error: "No searchable pages.",
      }] });
      if (path.endsWith("/deep-research/task/pause")) {
        run = { ...run, status: "paused" };
        return Response.json(run);
      }
      if (path.endsWith("/deep-research/task/resume")) {
        run = { ...run, status: "running" };
        return Response.json(run);
      }
      if (path.endsWith("/deep-research/task/cancel")) {
        run = { ...run, status: "cancelled" };
        return Response.json(run);
      }
      if (path.includes("/deep-research/") && path.endsWith("/history") && options?.method === "DELETE") {
        const id = path.split("/").at(-2);
        if (id === run.id) runDeleted = true;
        archivedAndOther = archivedAndOther.filter((entry) => entry.id !== id);
        return new Response(null, { status: 204 });
      }
      if (path.endsWith("/deep-research/task")) return Response.json(run);
      if (path.endsWith("/deep-research") && options?.method === "POST") return Response.json(run);
      if (path.endsWith("/deep-research")) {
        const records = [...(!runDeleted && run.status !== "queued" ? [run] : []), ...archivedAndOther];
        return Response.json(records.filter((entry) => !entry.archived_at || url.searchParams.get("include_archived") === "true"));
      }
      if (path.endsWith("/paper-cards/card")) return Response.json(card);
      if (path.endsWith("/paper-cards")) {
        const matched = url.searchParams.get("q") === "剪枝";
        return Response.json({ items: matched ? [card] : [], total: matched ? 1 : 0 });
      }
      if (path.endsWith("/papers")) return Response.json([version]);
      if (path.endsWith("/runs") || path.endsWith("/memories")) return Response.json([]);
      return Response.json([{ id: "project", name: "VLM" }]);
    });
  }

  it("starts whole-project research on GPT by default and controls the pinned task", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = requests();
    vi.stubGlobal("fetch", fetchMock);
    render(<WorkspacePage />);
    fireEvent.click(await screen.findByRole("link", { name: "深度研究" }));
    const input = await screen.findByLabelText("研究指令");
    fireEvent.change(input, { target: { value: question } });
    fireEvent.change(screen.getByLabelText("论文范围"), { target: { value: "selected" } });
    fireEvent.click(screen.getByRole("button", { name: "管理已选版本" }));
    fireEvent.click(screen.getByRole("link", { name: "深度研究" }));
    expect(screen.getByLabelText("研究指令")).toHaveValue(question);
    expect(screen.getByLabelText("论文范围")).toHaveValue("selected");
    fireEvent.change(screen.getByLabelText("论文范围"), { target: { value: "all" } });
    const launch = screen.getByRole("button", { name: "开始深度研究" });
    await waitFor(() => expect(launch).toBeEnabled());
    expect(screen.getByLabelText("分析模型")).toHaveValue("api");
    fireEvent.click(launch);
    await waitFor(() => {
      const submission = fetchMock.mock.calls.find(([url, options]) =>
        String(url).endsWith("/deep-research") && options?.method === "POST");
      expect(JSON.parse(String(submission?.[1]?.body))).toEqual({ question, model_profile: "api" });
    });
    expect(new URLSearchParams(window.location.search).get("deep-run")).toBe("task");
    for (const name of ["暂停", "继续", "取消任务"]) {
      const action = await screen.findByRole("button", { name });
      await waitFor(() => expect(action).toBeEnabled());
      fireEvent.click(action);
    }
    expect(await within(screen.getByRole("region", { name: question })).findByRole("status")).toHaveTextContent("已取消");
  });

  it("restores report prose and a reusable paper card with PDF-page links", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    window.history.replaceState(null, "", "/workspace/?project=project&view=deep-research&deep-run=task");
    vi.stubGlobal("fetch", requests({
      ...overview,
      status: "partial",
      progress: { total: 2, completed: 1, failed: 1, reused: 1, scanned_pages: 6, model_pages: 1 },
      result: {
        narrative_status: "generated",
        report_input_cards: 1,
        sections: [{ title: "研究路线", text: completedBody, card_ids: ["card"], sources: [{ ...source, card_id: "card" }] }],
        topics: [{ label: "视觉 Token 剪枝", count: 1, card_ids: ["card"] }],
        method_inventory: {
          scope_total: 2, cards_total: 1, classified_count: 1, unclassified_count: 0, unclassified_ids: [],
          labels: [
            { path: ["视觉 Token 压缩"], count: 1, card_ids: ["card"] },
            { path: ["视觉 Token 压缩", "注意力排序"], count: 1, card_ids: ["card"] },
          ],
          papers: [{ card_id: "card", version_id: version.id, title: version.title, matches: [{
            path: ["视觉 Token 压缩", "注意力排序"], evidence: source,
          }] }],
          missing: [{ version_id: "unread", title: "未完成扫描的论文" }],
        },
        card_titles: { card: version.title },
        experiments: [{
          card_id: "card", title: version.title, excerpt: "Layer 2, LLaVA, 3.2x",
          ...source, status: "source_verified", table: "Table 1", header: "Model Speedup", row: "LLaVA 3.2x",
        }],
      },
    }));
    render(<WorkspacePage />);
    expect(await screen.findByText(completedBody)).toBeInTheDocument();
    expect(screen.getByText("已完成 1 / 2 篇")).toBeInTheDocument();
    expect(screen.getByText("复用 1 篇")).toBeInTheDocument();
    const report = screen.getByRole("region", { name: "研究报告" });
    expect(within(report).getByText(/模型正文参考 1 篇论文卡/)).toBeInTheDocument();
    expect(within(report).getByRole("link", { name: "下载 Markdown" })).toHaveAttribute("href",
      "http://localhost:8000/api/v1/projects/project/deep-research/task/export/md");
    expect(within(report).getByText(/正文引用的原文/)).toBeInTheDocument();
    expect(screen.getByText("视觉 Token 剪枝 · 1 篇")).toBeInTheDocument();
    const inventory = screen.getByRole("region", { name: "逐篇方法归类" });
    expect(within(inventory).getByText(/已检查 1 \/ 2 篇论文卡/)).toBeInTheDocument();
    expect(within(inventory).getByText("注意力排序 · 1 篇")).toBeInTheDocument();
    expect(within(inventory).getByText("未完成扫描的论文")).toBeInTheDocument();
    expect(within(inventory).getAllByText("PDF 第 3 页")[0]).toHaveAttribute("href", "http://localhost:8000" + source.pdf_path);
    expect(within(screen.getByRole("region", { name: "实验证据" })).getByText("LLaVA 3.2x")).toBeInTheDocument();

    const log = screen.getByText("逐篇处理记录").closest("details")!;
    log.open = true;
    fireEvent(log, new Event("toggle"));
    expect(await screen.findByText("No searchable pages.")).toBeInTheDocument();

    const library = screen.getByRole("region", { name: "论文卡库" });
    fireEvent.change(within(library).getByLabelText("检索论文卡"), { target: { value: "剪枝" } });
    fireEvent.click(within(library).getByRole("button", { name: "检索" }));
    fireEvent.click(await within(library).findByRole("button", { name: version.title }));
    const detail = await within(library).findByRole("region", { name: version.title });
    expect(within(detail).getByText("在第二层进行视觉 Token 评分。")).toBeInTheDocument();
    expect(within(detail).getByText(source.quote)).toBeInTheDocument();
    expect(within(detail).getByText("PDF 第 3 页")).toHaveAttribute("href", "http://localhost:8000" + source.pdf_path);
  });

  it("confirms and removes only terminal records, closing the current deep link when that record is deleted", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const showModal = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, "showModal");
    const close = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, "close");
    Object.defineProperties(HTMLDialogElement.prototype, {
      showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
      close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; this.dispatchEvent(new Event("close")); } },
    });
    try {
      window.history.replaceState(null, "", "/workspace/?project=project&view=deep-research&deep-run=task#deep-task-progress");
      const fetchMock = requests({ ...overview, status: "completed", title: "当前任务报告" }, [
        { ...overview, id: "archived", title: "旧报告", archived_at: 100, status: "failed" },
        { ...overview, id: "active", title: "运行中的报告", status: "running" },
        { ...overview, id: "paused", title: "暂停的报告", status: "paused" },
        { ...overview, id: "other", title: "其他报告", status: "cancelled" },
      ]);
      vi.stubGlobal("fetch", fetchMock);
      render(<WorkspacePage />);
      await screen.findByRole("region", { name: "当前任务报告" });
      const history = within(screen.getByRole("region", { name: "任务记录" }));
      expect(history.getByRole("button", { name: /运行中的报告 执行中/ })).toBeInTheDocument();
      expect(history.queryByRole("button", { name: "删除记录 运行中的报告" })).toBeNull();
      expect(history.queryByRole("button", { name: "删除记录 暂停的报告" })).toBeNull();
      fireEvent.click(history.getByRole("checkbox", { name: "显示已归档记录" }));

      const archivedDelete = await history.findByRole("button", { name: "删除记录 旧报告" });
      fireEvent.click(archivedDelete);
      const dialog = within(screen.getByRole("dialog", { name: "删除深度研究记录" }));
      expect(dialog.getByRole("button", { name: "取消删除" })).toHaveFocus();
      fireEvent.click(dialog.getByRole("button", { name: "取消删除" }));
      expect(fetchMock.mock.calls.filter(([, options]) => options?.method === "DELETE")).toHaveLength(0);

      fireEvent.click(archivedDelete);
      fireEvent.click(dialog.getByRole("button", { name: "确认删除" }));
      await waitFor(() => expect(history.queryByRole("button", { name: "删除记录 旧报告" })).toBeNull());
      expect(new URLSearchParams(window.location.search).get("deep-run")).toBe("task");

      fireEvent.click(history.getByRole("button", { name: "删除记录 当前任务报告" }));
      fireEvent.click(dialog.getByRole("button", { name: "确认删除" }));
      await waitFor(() => expect(screen.queryByRole("region", { name: "当前任务报告" })).toBeNull());
      expect(new URLSearchParams(window.location.search).has("deep-run")).toBe(false);
      expect(window.location.hash).toBe("");
      expect(history.getByRole("button", { name: /运行中的报告 执行中/ })).toBeInTheDocument();
      expect(history.getByRole("status")).toHaveTextContent("任务记录已删除");
      expect(fetchMock.mock.calls.filter(([, options]) => options?.method === "DELETE").map(([url]) => new URL(String(url)).pathname))
        .toEqual(["/api/v1/projects/project/deep-research/archived/history", "/api/v1/projects/project/deep-research/task/history"]);

      fireEvent.click(history.getByRole("button", { name: "删除记录 其他报告" }));
      expect(dialog.getByText(/将永久删除「其他报告」/)).toBeInTheDocument();
    } finally {
      if (showModal) Object.defineProperty(HTMLDialogElement.prototype, "showModal", showModal);
      else Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
      if (close) Object.defineProperty(HTMLDialogElement.prototype, "close", close);
      else Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
    }
  });
});
