import { fireEvent, render, screen, within } from "@testing-library/react";

const source = {
  id: "S1", version_id: "paper-version", title: "A paper",
  page: 4, quote: "This quote comes from the selected PDF page.",
};
const version = { id: source.version_id, paper_id: "paper" };
const secondVersion = { id: "second-version", paper_id: "second-paper" };
const discussionAction = "用此问题发起多论文讨论";

describe("full-text research answers", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
    localStorage.clear();
  });

  it("queries the latest versions by default and anchors answer sentences to original PDF citations", async () => {
    const { RagPanel } = await import("../app/workspace/rag-panel");
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => Response.json({
      status: "answered", retrieval: "keyword", model: "Qwen", sources: [source, {
        id: "S2", version_id: secondVersion.id, title: "Another paper", page: 2, quote: "An independent source.",
      }],
      answer: [
        { text: "Grounded result.", source_ids: ["S1"] },
        { text: "Unresolved citation.", source_ids: ["outside-source"] },
      ],
    }));
    vi.stubGlobal("fetch", fetchMock);
    const onDiscuss = vi.fn();
    render(<RagPanel projectId="project" versions={[version, secondVersion]} selected={["another-version"]}
      capabilities={{ model: "Qwen", hybrid_configured: true }} onDiscuss={onDiscuss} />);
    fireEvent.change(screen.getByRole("textbox", { name: "全文问题" }), { target: { value: "What is evaluated?" } });
    fireEvent.click(screen.getByRole("button", { name: "查询论文全文" }));

    expect(await screen.findByText("Grounded result.")).toBeInTheDocument();
    expect(screen.queryByText("Unresolved citation.")).not.toBeInTheDocument();
    expect(fetchMock.mock.lastCall?.[0]).toBe("http://localhost:8000/api/v1/projects/project/rag/answer");
    expect(JSON.parse(String(fetchMock.mock.lastCall?.[1]?.body))).toEqual({
      question: "What is evaluated?", mode: "model", retrieval: "keyword",
    });
    const sources = screen.getByRole("list", { name: "原文引用" });
    expect(within(sources).getByText(source.quote)).toBeInTheDocument();
    expect(within(sources).getByRole("link", { name: "PDF 第 4 页" })).toHaveAttribute(
      "href", "http://localhost:8000/api/v1/projects/project/versions/paper-version/pdf#page=4",
    );
    expect(screen.getByRole("link", { name: "定位到引用 1" })).toHaveAttribute(
      "href", "#" + within(sources).getAllByRole("listitem")[0].id,
    );
    const firstSource = within(sources).getAllByRole("listitem")[0];
    const appendix = firstSource.closest("details")!;
    appendix.open = false;
    fireEvent.click(screen.getByRole("link", { name: "定位到引用 1" }));
    expect(appendix.open).toBe(true);
    expect(firstSource).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: discussionAction }));
    expect(onDiscuss).toHaveBeenCalledWith("What is evaluated?", [version.id, secondVersion.id]);
  });

  it("submits on Enter, keeps Shift+Enter and Chinese composition editable, and starts an independent question", async () => {
    const { RagPanel } = await import("../app/workspace/rag-panel");
    const fetchMock = vi.fn().mockResolvedValue(Response.json({
      status: "evidence_only", retrieval: "keyword", model: null, answer: [], sources: [source],
    }));
    vi.stubGlobal("fetch", fetchMock);
    render(<RagPanel projectId="project" versions={[version]} selected={[version.id]} capabilities={undefined} />);
    const editor = screen.getByRole("textbox", { name: "全文问题" });
    fireEvent.change(editor, { target: { value: "核对论文实验" } });
    fireEvent.keyDown(editor, { key: "Enter", shiftKey: true });
    fireEvent.keyDown(editor, { key: "Enter", isComposing: true });
    fireEvent.keyDown(editor, { key: "Enter", keyCode: 229 });
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.keyDown(editor, { key: "Enter" });
    expect(await screen.findByText(source.quote)).toBeInTheDocument();
    expect(editor).toHaveValue("");
    const historicalQuestions = screen.getByText("问答记录（1）");
    fireEvent.click(screen.getByRole("button", { name: "新问题" }));
    expect(editor).toHaveFocus();
    expect(editor).toHaveValue("");
    expect(screen.queryByText(source.quote)).not.toBeInTheDocument();
    fireEvent.click(historicalQuestions);
    fireEvent.click(screen.getByRole("button", { name: "核对论文实验" }));
    expect(screen.getByText(source.quote)).toBeInTheDocument();
  });

  it("requests the selected scope and clears old evidence while the new request runs", async () => {
    const { RagPanel } = await import("../app/workspace/rag-panel");
    let resolveNext: (value: Response) => void = () => undefined;
    const fetchMock = vi.fn<typeof fetch>().mockImplementationOnce(async () => Response.json({
      status: "evidence_only", retrieval: "keyword_fallback:vector_unconfigured", model: null,
      answer: [], sources: [source],
    })).mockImplementationOnce(() => new Promise((resolve) => { resolveNext = resolve; }));
    vi.stubGlobal("fetch", fetchMock);
    render(<RagPanel projectId="project" versions={[version]} selected={["paper-version"]}
      capabilities={{ model: null, hybrid_configured: true }} />);
    fireEvent.change(screen.getByRole("textbox", { name: "全文问题" }), { target: { value: "Check my evidence" } });
    fireEvent.click(screen.getByLabelText("检索设置"));
    fireEvent.change(screen.getByRole("combobox", { name: "检索范围" }), { target: { value: "selected" } });
    fireEvent.change(screen.getByRole("combobox", { name: "问答检索方式" }), { target: { value: "hybrid" } });
    fireEvent.click(screen.getByRole("button", { name: "查询论文全文" }));
    expect(await screen.findByText(source.quote)).toBeInTheDocument();
    expect(screen.getByText("关键词检索（混合检索暂不可用）")).toBeInTheDocument();
    expect(JSON.parse(String(fetchMock.mock.lastCall?.[1]?.body))).toEqual({
      question: "Check my evidence", mode: "evidence", retrieval: "hybrid", version_ids: ["paper-version"],
    });
    fireEvent.change(screen.getByRole("textbox", { name: "全文问题" }), { target: { value: "Ask another question" } });
    fireEvent.click(screen.getByRole("button", { name: "查询论文全文" }));
    expect(screen.queryByText(source.quote)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("首次混合检索会构建向量索引");
    resolveNext(Response.json({
      status: "insufficient_evidence", retrieval: "keyword", model: null, answer: [], sources: [],
    }));
    expect(await screen.findByText("证据不足")).toBeInTheDocument();
  });

  it("restores an answer and keeps the selected versions of the saved question after reopening", async () => {
    const { RagPanel } = await import("../app/workspace/rag-panel");
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => Response.json({
      status: "evidence_only", retrieval: "keyword", model: null, answer: [], sources: [source],
    }));
    vi.stubGlobal("fetch", fetchMock);
    const versions = [version, secondVersion, { id: "newer-scope", paper_id: version.paper_id }];
    const savedScope = [version.id, secondVersion.id];
    const first = render(<RagPanel projectId="saved" versions={versions} selected={savedScope} capabilities={undefined} />);
    fireEvent.change(screen.getByRole("textbox", { name: "全文问题" }), { target: { value: "Check the older version" } });
    fireEvent.click(screen.getByLabelText("检索设置"));
    fireEvent.change(screen.getByRole("combobox", { name: "检索范围" }), { target: { value: "selected" } });
    fireEvent.click(screen.getByRole("button", { name: "查询论文全文" }));
    expect(await screen.findByText(source.quote)).toBeInTheDocument();
    first.unmount();

    const onDiscuss = vi.fn();
    render(<RagPanel projectId="saved" versions={versions} selected={["newer-scope"]} capabilities={undefined} onDiscuss={onDiscuss} />);
    expect(await screen.findByText(source.quote)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: discussionAction }));
    expect(onDiscuss).toHaveBeenCalledWith("Check the older version", savedScope);
    fireEvent.click(screen.getByRole("button", { name: "编辑问题" }));
    expect(screen.getByRole("textbox", { name: "全文问题" })).toHaveValue("Check the older version");
    fireEvent.click(screen.getByRole("button", { name: "查询论文全文" }));
    expect(JSON.parse(String(fetchMock.mock.lastCall?.[1]?.body)).version_ids).toEqual(savedScope);
    expect(await screen.findByText(source.quote)).toBeInTheDocument();
  });

  const oversizedScope = [version, ...Array.from({ length: 12 }, (_, index) => ({
    id: `version-${index}`, paper_id: `paper-${index}`,
  }))];
  it.each([
    { name: "only one paper", versions: [version], selected: [version.id] },
    { name: "two versions of one paper", versions: [version, { id: "revision", paper_id: version.paper_id }],
      selected: [version.id, "revision"] },
    { name: "a removed version", versions: [version, secondVersion], selected: [version.id, secondVersion.id, "removed"] },
    { name: "more than twelve papers", versions: oversizedScope, selected: oversizedScope.map((item) => item.id) },
  ])("keeps the evidence readable without a discussion action for $name", async ({ versions, selected }) => {
    const { RagPanel } = await import("../app/workspace/rag-panel");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({
      status: "evidence_only", retrieval: "keyword", model: null, answer: [], sources: [source],
    })));
    render(<RagPanel projectId="project" versions={versions} selected={selected} capabilities={undefined} onDiscuss={vi.fn()} />);
    fireEvent.change(screen.getByRole("textbox", { name: "全文问题" }), { target: { value: "What is evaluated?" } });
    fireEvent.click(screen.getByLabelText("检索设置"));
    fireEvent.change(screen.getByRole("combobox", { name: "检索范围" }), { target: { value: "selected" } });
    fireEvent.click(screen.getByRole("button", { name: "查询论文全文" }));
    expect(await screen.findByText(source.quote)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: discussionAction })).not.toBeInTheDocument();
  });

  it("uses the remote GPT profile by default and restores the previous answer after reload", async () => {
    const { RagPanel } = await import("../app/workspace/rag-panel");
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => Response.json({
      status: "answered", retrieval: "keyword", model: "GPT", model_profile: "api",
      answer: [{ text: "Grounded remote result.", source_ids: ["S1"] }], sources: [source],
    }));
    vi.stubGlobal("fetch", fetchMock);
    const props = {
      projectId: "remote",
      versions: [version],
      selected: [source.version_id],
      capabilities: {
        model: "GPT", hybrid_configured: false, default_model_profile: "api" as const,
        models: [{ id: "api" as const, kind: "api" as const, label: "GPT" }],
      },
    };
    const first = render(<RagPanel {...props} />);
    fireEvent.click(screen.getByLabelText("检索设置"));
    const mode = screen.getByRole("combobox", { name: "回答模式" });
    expect(mode).toHaveValue("api");
    fireEvent.change(screen.getByRole("textbox", { name: "全文问题" }), { target: { value: "Explain the evidence" } });
    fireEvent.click(screen.getByRole("button", { name: "查询论文全文" }));
    expect(await screen.findByText("Grounded remote result.")).toBeInTheDocument();
    expect(JSON.parse(String(fetchMock.mock.lastCall?.[1]?.body))).toMatchObject({ mode: "model", model_profile: "api" });
    expect(screen.getByText("关键词检索 · 远程 API · GPT")).toBeInTheDocument();

    first.unmount();
    render(<RagPanel {...props} />);
    expect(await screen.findByText("Grounded remote result.")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("检索设置"));
    expect(screen.getByRole("combobox", { name: "回答模式" })).toHaveValue("api");
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
});
