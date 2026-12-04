import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

function openForm() {
  const summary = screen.getByText("导入论文");
  summary.closest("details")!.open = true;
  const form = screen.getByRole("form", { name: "手动导入论文" });
  const input = within(form).getByLabelText("PDF 文件");
  const pdf = new File(["fake-pdf"], "initial.pdf", { type: "application/pdf" });
  fireEvent.change(input, { target: { files: [pdf] } });
  return { form, input };
}

describe("paper import preview", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
  });

  it("requires a separate confirmation, passes the guard, and returns to preview after a stale import", async () => {
    const { PaperImport } = await import("../app/workspace/paper-import");
    const onImported = vi.fn();
    const version = { id: "v1", title: "One" };
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ status: "new_paper", title: "One", matches: [], preview_token: "guard-one" }))
      .mockResolvedValueOnce(Response.json({ detail: { code: "paper_preview_stale", message: "Stale" } }, { status: 409 }))
      .mockResolvedValueOnce(Response.json({
        status: "same_pdf", title: "One", matches: [{ paper_id: "paper", title: "One", reasons: ["sha256"] }],
      }))
      .mockResolvedValueOnce(Response.json({ version, created: false }));
    vi.stubGlobal("fetch", fetchMock);
    render(<PaperImport projectId="demo" onImported={onImported} />);
    const { form } = openForm();

    fireEvent.submit(form);
    expect(await screen.findByText("新论文")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("http://localhost:8000/api/v1/projects/demo/imports/preview");
    expect((fetchMock.mock.calls[0]?.[1]?.body as FormData).has("preview_token")).toBe(false);
    expect(onImported).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "导入新论文" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("请重新预检后确认");
    expect(fetchMock.mock.calls[1]?.[0]).toBe("http://localhost:8000/api/v1/projects/demo/imports");
    expect((fetchMock.mock.calls[1]?.[1]?.body as FormData).get("preview_token")).toBe("guard-one");
    expect(screen.queryByRole("button", { name: "导入新论文" })).toBeNull();
    expect(onImported).not.toHaveBeenCalled();

    fireEvent.submit(form);
    expect(await screen.findByText("PDF 已存在")).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "匹配论文" })).toHaveTextContent("One · 相同 PDF");
    fireEvent.click(screen.getByRole("button", { name: "使用已有版本" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledExactlyOnceWith(version));
    expect((fetchMock.mock.calls[3]?.[1]?.body as FormData).has("preview_token")).toBe(false);
  });

  it("discards an in-flight preview on form change and displays blocked conflict matches", async () => {
    const { PaperImport } = await import("../app/workspace/paper-import");
    let resolvePreview!: (response: Response) => void;
    const fetchMock = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => new Promise((resolve) => { resolvePreview = resolve; }))
      .mockResolvedValueOnce(Response.json({
        status: "conflict", title: "Conflicting paper", matches: [{ paper_id: "one", title: "Existing paper", reasons: ["doi"] }],
      }))
      .mockResolvedValueOnce(Response.json({
        status: "new_version", title: "Conflicting paper", matches: [{ paper_id: "one", title: "Existing paper", reasons: ["doi"] }],
      }));
    vi.stubGlobal("fetch", fetchMock);
    const onImported = vi.fn();
    render(<PaperImport projectId="demo" onImported={onImported} />);
    const { form, input } = openForm();

    fireEvent.submit(form);
    const firstSignal = fetchMock.mock.calls[0]?.[1]?.signal;
    fireEvent.change(input, { target: { files: [new File(["second"], "second.pdf", { type: "application/pdf" })] } });
    expect(firstSignal?.aborted).toBe(true);
    fireEvent.submit(form);
    expect(await screen.findByText("论文标识冲突")).toBeInTheDocument();
    await act(async () => {
      resolvePreview(Response.json({ status: "new_paper", title: "Stale match", matches: [] }));
    });
    expect(screen.queryByText("Stale match")).toBeNull();
    expect(screen.getByRole("list", { name: "匹配论文" })).toHaveTextContent("Existing paper · DOI");
    expect(screen.queryByRole("button", { name: /导入新/ })).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(onImported).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "重新预检" }));
    expect(await screen.findByRole("button", { name: "导入新版本" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
});
