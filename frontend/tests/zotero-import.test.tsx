import { fireEvent, render, screen, waitFor } from "@testing-library/react";

function body(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status });
}

function openImport() {
  const summary = screen.getByText("从 Zotero 导入");
  const details = summary.closest("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle"));
}

describe("Zotero integration", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
  });

  it("only reads records after opening and passes the imported version back to the shelf", async () => {
    const { ZoteroImport } = await import("../app/workspace/zotero-import");
    const selected = { key: "PNR23746", title: "FastV", item_type: "journalArticle", creators: ["Chen"], year: "2024" };
    const version = {
      id: "version-1", title: "FastV",
      zotero_sources: [{ item_key: "PNR23746", attachment_key: "VNZ82399" }],
    };
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/collections")) return body({ collections: [] });
      if (url.pathname.endsWith("/attachments")) {
        return body({ attachments: [{ key: "VNZ82399", title: "Published PDF", filename: "fastv.pdf" }] });
      }
      if (url.pathname.endsWith("/imports")) return body({ version, created: false });
      return body({ items: [selected], next_start: null });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onImported = vi.fn();
    render(<ZoteroImport projectId="project-1" onImported={onImported} />);
    expect(fetchMock).not.toHaveBeenCalled();
    openImport();
    fireEvent.click(await screen.findByRole("button", { name: /FastV/ }));
    expect(await screen.findByRole("combobox", { name: "PDF 附件" })).toHaveValue("VNZ82399");
    fireEvent.click(screen.getByRole("button", { name: "导入所选 PDF" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledExactlyOnceWith(version));
    expect(fetchMock.mock.lastCall?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({ item_key: "PNR23746", attachment_key: "VNZ82399" }),
    });
    expect(await screen.findByText(/已关联 Zotero 来源/)).toBeInTheDocument();
  });

  it("browses collections and retries only failed items in a sequential batch", async () => {
    const { ZoteroImport } = await import("../app/workspace/zotero-import");
    const first = { key: "PNR23746", title: "FastV", creators: ["Chen"], year: "2024" };
    const second = { key: "SPRV2345", title: "SparseVLM", creators: ["Zhang"], year: "2025" };
    const attempts: string[] = [];
    let releaseFirst: (response: Response) => void = () => {
      throw new Error("The first request has not started.");
    };
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, options) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/collections")) return body({ collections: [
        { key: "VISN3444", name: "多模态", parent_key: null },
        { key: "TOKN3444", name: "Token 剪枝", parent_key: "VISN3444" },
      ] });
      if (url.pathname.endsWith("/attachments")) {
        const isFirst = url.pathname.includes(first.key);
        return body({ attachments: [
          { key: isFirst ? "VNZ82399" : "PDF82399", title: "Published PDF", filename: isFirst ? "fastv.pdf" : "sparsevlm.pdf" },
        ] });
      }
      if (url.pathname.endsWith("/imports")) {
        const { item_key: itemKey } = JSON.parse(String(options?.body));
        attempts.push(itemKey);
        if (itemKey === first.key) return new Promise((resolve) => { releaseFirst = resolve; });
        if (attempts.length === 2) return body({ detail: { code: "zotero_file_missing", message: "Missing" } }, 404);
        return body({ version: { id: "version-2", title: second.title }, created: true }, 201);
      }
      return body({ items: url.searchParams.get("collection_key") === "TOKN3444" ? [first, second] : [], next_start: null });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onImported = vi.fn();
    render(<ZoteroImport projectId="project-1" onImported={onImported} />);
    openImport();
    expect(await screen.findByRole("option", { name: "多模态 / Token 剪枝" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Zotero 文件夹" }), { target: { value: "TOKN3444" } });
    fireEvent.click(await screen.findByRole("button", { name: /FastV Chen/ }));
    await screen.findByRole("option", { name: "Published PDF" });
    fireEvent.click(screen.getByRole("button", { name: "加入批量导入" }));
    fireEvent.click(screen.getByRole("button", { name: /SparseVLM Zhang/ }));
    await screen.findByRole("option", { name: "Published PDF" });
    fireEvent.click(screen.getByRole("button", { name: "加入批量导入" }));
    fireEvent.click(screen.getByRole("button", { name: "导入或重试队列" }));
    await waitFor(() => expect(attempts).toEqual([first.key]));
    releaseFirst(body({ version: { id: "version-1", title: first.title }, created: true }, 201));
    expect(await screen.findByRole("alert")).toHaveTextContent("无法读取这份附件");
    expect(await screen.findByText("本批次已完成 1 / 2 项。")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "导入或重试队列" }));
    expect(await screen.findByText("本批次已完成 1 / 1 项。")).toBeInTheDocument();
    expect(attempts).toEqual([first.key, second.key, second.key]);
    expect(onImported.mock.calls.map(([paper]) => paper.id)).toEqual(["version-1", "version-2"]);
  });

  it("guides the user to the local setting when Zotero denies access", async () => {
    const { ZoteroImport } = await import("../app/workspace/zotero-import");
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => body({
      detail: { code: "zotero_disabled", message: "Forbidden" },
    }, 503)));
    render(<ZoteroImport projectId="project-1" onImported={vi.fn()} />);
    openImport();
    expect(await screen.findByRole("alert")).toHaveTextContent("设置 → 高级");
  });

  it("lets a failed page be retried or left without restarting the search", async () => {
    const { ZoteroImport } = await import("../app/workspace/zotero-import");
    const starts: string[] = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/collections")) return body({ collections: [] });
      const start = url.searchParams.get("start")!;
      starts.push(start);
      if (start === "20" && starts.length === 2) return body({ detail: "暂时无法读取此页" }, 502);
      return body({
        items: [{ key: start, title: "Paper " + start, creators: [], year: null }],
        next_start: start === "0" ? 20 : null,
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<ZoteroImport projectId="project" onImported={vi.fn()} />);
    openImport();

    fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法读取此页");
    expect(screen.getByRole("button", { name: "上一页" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "重试当前页" }));
    expect(await screen.findByRole("button", { name: "Paper 20" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "上一页" }));
    expect(await screen.findByRole("button", { name: "Paper 0" })).toBeInTheDocument();
    expect(starts).toEqual(["0", "20", "20", "0"]);
  });

  it("previews a whole collection and imports a revised attachment without clearing the old status first", async () => {
    const { ZoteroImport } = await import("../app/workspace/zotero-import");
    const collection = { key: "ROOTTEST", name: "多模态", parent_key: null };
    const child = { key: "CHILDKEY", name: "剪枝", parent_key: collection.key };
    const paper = { key: "FIRSTKEY", title: "Token Pruning", item_type: "journalArticle", creators: [], year: "2026", collection_keys: [child.key] };
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/collections")) return body({ collections: [collection, child] });
      if (url.pathname.endsWith("/preview")) {
        const recursive = url.searchParams.get("recursive") === "true";
        return body({
          collection_key: collection.key, collection_keys: recursive ? [collection.key, child.key] : [collection.key],
          items: recursive ? [
            { ...paper, status: "ready", attachments: [{ key: "PDF12345", filename: "paper.pdf", title: "", status: "ready" }] },
            { ...paper, key: "MISSING1", title: "Abstract only", status: "missing_pdf", attachments: [] },
            { ...paper, key: "EXISTS01", title: "Existing paper", status: "imported", attachments: [{ key: "OLDPDF01", title: "Already imported", status: "imported" }] },
          ] : [],
        });
      }
      if (url.pathname.endsWith("/imports")) return body({ version: { id: "version", title: paper.title }, created: true }, 201);
      return body({ items: [], next_start: null });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onImported = vi.fn();
    render(<ZoteroImport projectId="project" onImported={onImported} />);
    openImport();
    expect(await screen.findByRole("option", { name: "多模态" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Zotero 文件夹" }), { target: { value: "ROOTTEST" } });
    const preview = screen.getByRole("button", { name: "预检文件夹" });
    fireEvent.click(preview);
    expect(await screen.findByText(/2 个文件夹 · 3 篇论文 · 1 份 PDF 待导入.*1 篇无 PDF/)).toBeInTheDocument();
    const includeChildren = screen.getByRole("checkbox", { name: "包含子文件夹" });
    fireEvent.click(includeChildren);
    expect(screen.queryByRole("button", { name: "导入 1 份文件夹 PDF" })).toBeNull();
    fireEvent.click(preview);
    expect(await screen.findByText("1 个文件夹 · 0 篇论文 · 0 份 PDF 待导入")).toBeInTheDocument();
    fireEvent.click(includeChildren);
    fireEvent.click(preview);
    fireEvent.click(await screen.findByRole("button", { name: "导入 1 份文件夹 PDF" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("button", { name: "清理已导入" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "导入 0 份文件夹 PDF" })).toBeDisabled();
    fireEvent.click(preview);
    fireEvent.click(await screen.findByRole("button", { name: "导入 1 份文件夹 PDF" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(2));
    const imports = fetchMock.mock.calls.filter(([, options]) => options?.method === "POST");
    expect(imports.map(([, options]) => JSON.parse(String(options?.body)))).toEqual(Array(2).fill({
      item_key: "FIRSTKEY", attachment_key: "PDF12345",
    }));
    fireEvent.click(await screen.findByRole("button", { name: "清理已导入" }));
    expect(screen.queryByRole("region", { name: "Zotero 批量导入" })).toBeNull();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
});
