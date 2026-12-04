import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { PaperOrganizing, PaperVersion } from "../app/workspace/api";

describe("workspace library", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
    window.history.replaceState(null, "", "/workspace/?project=saved-project&view=library");
  });

  it("restores the project bookmark and filters paginated versions by metadata and selection", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const papers = Array.from({ length: 13 }, (_, index) => ({
      id: String(index + 1), paper_id: String(index + 1),
      title: "Paper " + (index + 1), sha256: String(index + 1).padStart(64, "0"), page_count: 1, searchable_pages: 1,
      bibtex_key: index === 12 ? "last-citation" : null,
      ...(index === 12 ? { zotero_sources: [{ item_key: "test" }] } : {}),
    }));
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/capabilities")) return Response.json({ model: null });
      if (path.endsWith("/papers")) return Response.json(papers);
      if (path.endsWith("/runs") || path.endsWith("/memories")) return Response.json([]);
      return Response.json([{ id: "other", name: "另一项目" }, { id: "saved-project", name: "我的论文" }]);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<WorkspacePage />);
    const library = await screen.findByRole("region", { name: "论文版本" });
    expect(await within(library).findByRole("checkbox", { name: "Paper 1" })).toBeChecked();
    expect(within(library).queryByRole("checkbox", { name: "Paper 13" })).toBeNull();
    expect(fetchMock.mock.calls.some(([input]) => String(input).endsWith("/saved-project/papers"))).toBe(true);
    fireEvent.click(within(library).getByRole("button", { name: "下一页" }));
    fireEvent.click(within(library).getByRole("checkbox", { name: "Paper 13" }));
    fireEvent.change(within(library).getByRole("combobox", { name: "筛选论文版本" }), { target: { value: "selected" } });
    expect(within(library).getAllByRole("checkbox")).toHaveLength(3);
    fireEvent.change(within(library).getByRole("searchbox", { name: "检索论文元数据" }), { target: { value: "last-citation" } });
    expect(within(library).getAllByRole("checkbox")).toHaveLength(1);
    expect(within(library).getByRole("checkbox", { name: "Paper 13" })).toBeChecked();
    expect(within(library).getByText("来源 · Zotero")).toBeInTheDocument();
  });

  it("groups versions, keeps selected history operable, and edits paper-level metadata", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const papers: PaperVersion[] = [
      { id: "latest", paper_id: "article", title: "Current paper", sha256: "a".repeat(64), page_count: 2, searchable_pages: 2 },
      { id: "other", paper_id: "other", title: "Other paper", sha256: "d".repeat(64), page_count: 1, searchable_pages: 1,
        tags: ["剪枝", "vlm"] },
      { id: "old", paper_id: "article", title: "Earlier release", sha256: "b".repeat(64), page_count: 2, searchable_pages: 2,
        zotero_sources: [{ item_key: "old", attachment_key: "pdf", item_version: 1, attachment_version: 1, server_id: "local" }] },
      { id: "oldest", paper_id: "article", title: "First release", sha256: "c".repeat(64), page_count: 2, searchable_pages: 2 },
    ];
    let paperMetadata: Omit<PaperOrganizing, "paper_id"> = {
      tags: ["剪枝", "VLM"], reading_status: "unread",
      authors: ["Jane Doe"], year: 2024, venue: "CVPR", source_url: "example.org/paper", doi: "10.1234/example",
    };
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, options) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/capabilities")) return Response.json({ model: null });
      if (path.endsWith("/papers")) {
        return Response.json(papers.map((paper) => paper.paper_id === "article" ? { ...paper, ...paperMetadata } : paper));
      }
      if (path.endsWith("/papers/article") && options?.method === "PATCH") {
        paperMetadata = { ...paperMetadata, ...JSON.parse(String(options.body)) };
        return Response.json({ paper_id: "article", ...paperMetadata });
      }
      if (path.endsWith("/runs") || path.endsWith("/memories")) return Response.json([]);
      return Response.json([{ id: "saved-project", name: "我的论文" }]);
    });
    vi.stubGlobal("fetch", fetchMock);
    const workspace = render(<WorkspacePage />);
    const library = await screen.findByRole("region", { name: "论文版本" });
    expect(await within(library).findByRole("checkbox", { name: /^Current paper.*最新版本/ })).toBeChecked();
    expect(within(library).getByText(/2 篇论文/)).toBeInTheDocument();
    const tagSelector = within(library).getByRole("combobox", { name: "按标签筛选" });
    expect(within(tagSelector).getAllByRole("option", { name: /^vlm$/i })).toHaveLength(1);
    expect(within(tagSelector).getByRole("option", { name: "VLM" })).toHaveValue("vlm");
    fireEvent.change(tagSelector, { target: { value: "vlm" } });
    expect(within(library).getAllByRole("checkbox")).toHaveLength(2);
    fireEvent.change(tagSelector, { target: { value: "" } });
    expect(within(library).queryByRole("checkbox", { name: /^Earlier release/ })).toBeNull();
    expect(within(library).getByText("Jane Doe · 2024 · CVPR")).toBeInTheDocument();
    expect(within(library).getByText("DOI 10.1234/example")).toBeInTheDocument();
    fireEvent.change(within(library).getByRole("combobox", { name: "筛选论文版本" }), { target: { value: "zotero" } });
    expect(within(library).getByText("来源 · Zotero")).toBeInTheDocument();
    expect(within(library).queryByRole("checkbox", { name: "Other paper" })).toBeNull();
    const metadataSearch = within(library).getByRole("searchbox", { name: "检索论文元数据" });
    fireEvent.change(metadataSearch, { target: { value: "Earlier release" } });
    expect(within(library).getByRole("checkbox", { name: /^Earlier release/ })).toBeInTheDocument();
    fireEvent.change(metadataSearch, { target: { value: "" } });
    fireEvent.click(within(library).getByRole("button", { name: "历史版本（2）" }));
    expect(within(library).getByRole("link", { name: /^打开 Earlier release/ })).toHaveAttribute("href",
      "http://localhost:8000/api/v1/projects/saved-project/versions/old/pdf");
    fireEvent.click(within(library).getByRole("checkbox", { name: /^Current paper/ }));
    const earlier = within(library).getByRole("checkbox", { name: /^Earlier release/ });
    fireEvent.click(earlier);
    fireEvent.click(within(library).getByRole("button", { name: "折叠历史版本" }));
    fireEvent.change(within(library).getByRole("combobox", { name: "筛选论文版本" }), { target: { value: "selected" } });
    expect(earlier).toBeChecked();
    expect(within(library).queryByRole("checkbox", { name: /^First release/ })).toBeNull();
    fireEvent.click(earlier);
    expect(within(library).queryByRole("checkbox", { name: /^Current paper/ })).toBeNull();

    fireEvent.change(within(library).getByRole("combobox", { name: "筛选论文版本" }), { target: { value: "all" } });
    fireEvent.click(within(library).getByRole("button", { name: "整理 Current paper" }));
    const editor = within(library).getByRole("form", { name: "整理 Current paper" });
    fireEvent.change(within(editor).getByRole("combobox", { name: "阅读状态" }), { target: { value: "reading" } });
    fireEvent.click(within(editor).getByRole("button", { name: "保存整理" }));
    await waitFor(() => expect(within(library).getByText("已保存")).toBeInTheDocument());
    const metadataUpdate = fetchMock.mock.calls.find(([, options]) => options?.method === "PATCH");
    expect(metadataUpdate?.[0]).toBe("http://localhost:8000/api/v1/projects/saved-project/papers/article");
    expect(JSON.parse(String(metadataUpdate?.[1]?.body))).toEqual({ reading_status: "reading" });

    fireEvent.click(within(library).getByRole("button", { name: "整理 Current paper" }));
    fireEvent.change(within(editor).getByRole("textbox", { name: "标签（每行一个）" }), { target: { value: "剪枝\n多模态" } });
    fireEvent.click(within(editor).getByRole("button", { name: "保存整理" }));
    expect(await within(library).findByRole("option", { name: "多模态" })).toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([, options]) => options?.method === "PATCH").map(([, options]) =>
      JSON.parse(String(options?.body)))).toEqual([{ reading_status: "reading" }, { tags: ["剪枝", "多模态"] }]);

    fireEvent.click(within(library).getByRole("button", { name: "整理 Current paper" }));
    fireEvent.change(within(editor).getByRole("textbox", { name: "标题" }), { target: { value: "Corrected title" } });
    fireEvent.change(within(editor).getByRole("textbox", { name: "作者（每行一个）" }), { target: { value: "" } });
    fireEvent.change(within(editor).getByRole("spinbutton", { name: "发表年份" }), { target: { value: "" } });
    fireEvent.change(within(editor).getByRole("textbox", { name: "来源链接" }), { target: { value: "" } });
    fireEvent.change(within(editor).getByRole("textbox", { name: "期刊或会议" }), { target: { value: "ECCV" } });
    fireEvent.change(within(editor).getByRole("textbox", { name: "arXiv ID" }), { target: { value: "2601.12345" } });
    fireEvent.click(within(editor).getByRole("button", { name: "保存整理" }));
    expect(await within(library).findByRole("checkbox", { name: /^Corrected title.*最新版本/ })).toBeInTheDocument();
    expect(within(library).getByText("DOI 10.1234/example · arXiv 2601.12345")).toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([, options]) => options?.method === "PATCH").at(-1)?.[1]?.body).toEqual(
      JSON.stringify({ title: "Corrected title", authors: [], year: null, venue: "ECCV", arxiv_id: "2601.12345", source_url: null }),
    );

    workspace.unmount();
    render(<WorkspacePage />);
    expect(await screen.findByRole("option", { name: "多模态" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "按阅读状态筛选" }), { target: { value: "reading" } });
    fireEvent.change(screen.getByRole("combobox", { name: "按标签筛选" }), { target: { value: "多模态" } });
    fireEvent.change(screen.getByRole("searchbox", { name: "检索论文元数据" }), { target: { value: "ECCV 2601.12345" } });
    expect(screen.getByRole("checkbox", { name: /^Corrected title/ })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Other paper" })).toBeNull();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
});
