import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const projectsPath = "/api/v1/projects";
const trial = { id: "trial", name: "导入验收" };
const library = { id: "library", name: "正式文献库" };
const historyFor = (id: string) => `paper-workbench:q-and-a:v1:${id}`;

function mockProjects(startingProjects: typeof trial[]) {
  let projects = startingProjects;
  const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, options) => {
    const { pathname } = new URL(String(input));
    if (pathname === projectsPath) return Response.json(projects);
    if (pathname === `${projectsPath}/capabilities`) return Response.json({ model: null });
    if (/\/(papers|runs|memories)$/.test(pathname)) return Response.json([]);
    const id = pathname.split("/").at(-1);
    const project = projects.find((item) => item.id === id);
    if (!project) return Response.json({ detail: "Project not found." }, { status: 404 });
    if (options?.method === "PATCH") {
      const updated = { ...project, name: JSON.parse(String(options.body)).name };
      projects = projects.map((item) => item.id === id ? updated : item);
      return Response.json(updated);
    }
    if (options?.method === "DELETE") {
      projects = projects.filter((item) => item.id !== id);
      return new Response(null, { status: 204 });
    }
    return Response.json({ ...project, paper_count: 2, run_count: 1, active_run_count: 0 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("workspace project management", () => {
  const showModal = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, "showModal");
  const close = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, "close");

  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_API_BASE", "http://localhost:8000");
    window.history.replaceState(null, "", "/workspace/?project=trial&view=library&run=old&deep-run=old-job#project-library");
    Object.defineProperties(HTMLDialogElement.prototype, {
      showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
      close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; this.dispatchEvent(new Event("close")); } },
    });
  });

  afterEach(() => {
    if (showModal) Object.defineProperty(HTMLDialogElement.prototype, "showModal", showModal);
    else Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
    if (close) Object.defineProperty(HTMLDialogElement.prototype, "close", close);
    else Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    localStorage.clear();
  });

  it("renames the current project, confirms deletion and switches to a remaining project", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    const fetchMock = mockProjects([trial, library]);
    localStorage.setItem(historyFor(trial.id), "[]");
    localStorage.setItem(historyFor(library.id), "[]");
    render(<WorkspacePage />);

    fireEvent.click(await screen.findByRole("button", { name: "管理项目" }));
    const editor = within(screen.getByRole("dialog", { name: "管理项目" }));
    const name = await editor.findByRole("textbox", { name: "项目名称" });
    expect(name).toHaveValue(trial.name);
    expect(editor.getByText("2 篇论文 · 1 条研究任务")).toBeVisible();
    fireEvent.change(name, { target: { value: "待清理验收" } });
    fireEvent.click(editor.getByRole("button", { name: "保存名称" }));
    expect(await screen.findByRole("option", { name: "待清理验收" })).toHaveValue(trial.id);
    expect(new URLSearchParams(window.location.search).get("project")).toBe(trial.id);

    fireEvent.click(screen.getByRole("button", { name: "管理项目" }));
    const remove = await within(screen.getByRole("dialog", { name: "管理项目" })).findByRole("button", { name: "删除项目" });
    fireEvent.click(remove);
    const confirmation = within(screen.getByRole("dialog", { name: "删除项目" }));
    expect(confirmation.getByText(/待清理验收.*2 篇论文.*1 条研究任务/)).toBeVisible();
    expect(confirmation.getByRole("button", { name: "返回" })).toHaveFocus();
    fireEvent.click(confirmation.getByRole("button", { name: "返回" }));
    expect(fetchMock.mock.calls.some(([, options]) => options?.method === "DELETE")).toBe(false);

    fireEvent.click(within(screen.getByRole("dialog", { name: "管理项目" })).getByRole("button", { name: "删除项目" }));
    fireEvent.click(confirmation.getByRole("button", { name: "确认删除项目" }));
    expect(await screen.findByText("项目已删除。")).toBeVisible();
    expect(screen.getByRole("combobox", { name: "切换项目" })).toHaveValue(library.id);
    expect(screen.queryByRole("option", { name: "待清理验收" })).toBeNull();
    expect(window.location.search).toBe("?view=library&project=library");
    expect(window.location.hash).toBe("");
    expect(localStorage.getItem(historyFor(trial.id))).toBeNull();
    expect(localStorage.getItem(historyFor(library.id))).toBe("[]");
  });

  it("returns to project creation after removing the last project", async () => {
    const { default: WorkspacePage } = await import("../app/workspace/page");
    mockProjects([trial]);
    render(<WorkspacePage />);
    fireEvent.click(await screen.findByRole("button", { name: "管理项目" }));
    const editor = within(screen.getByRole("dialog", { name: "管理项目" }));
    fireEvent.click(await editor.findByRole("button", { name: "删除项目" }));
    fireEvent.click(screen.getByRole("button", { name: "确认删除项目" }));
    expect(await screen.findByRole("button", { name: "创建项目" })).toBeVisible();
    await waitFor(() => expect(window.location.search).toBe("?view=library"));
    expect(screen.queryByText("此链接指向的项目不存在。请选择要打开的项目。")).toBeNull();
  });
});
