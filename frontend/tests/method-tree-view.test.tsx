import { fireEvent, render, screen, within } from "@testing-library/react";

import { MethodTreeView } from "../app/workspace/method-tree-view";
import type { MethodTreeApi, MethodTreeSnapshot } from "../app/workspace/method-tree-view";

const snapshot: MethodTreeSnapshot = {
  nodes: [
    { id: "root", parent_id: null, name: "视觉 Token", description: "", direct_count: 1, subtree_count: 2, paper_ids: ["p1"] },
    { id: "leaf", parent_id: "root", name: "注意力评分", description: "", direct_count: 2, subtree_count: 2, paper_ids: ["p1", "p2"] },
    { id: "other", parent_id: null, name: "结构稀疏", description: "", direct_count: 1, subtree_count: 1, paper_ids: ["p2"] },
  ],
  papers: [
    { id: "p1", title: "FastV", version_id: "v1" },
    { id: "p2", title: "Sparse VLM", version_id: "v2" },
    { id: "p3", title: "Unsorted Paper", version_id: null },
  ],
  unassigned_paper_ids: ["p3"],
};

function api(): MethodTreeApi {
  return {
    read: vi.fn(async () => snapshot),
    createNode: vi.fn(async () => snapshot),
    updateNode: vi.fn(async () => snapshot),
    deleteNode: vi.fn(async () => snapshot),
    setMembership: vi.fn(async () => snapshot),
  };
}

function node(id: string) {
  return snapshot.nodes.find((entry) => entry.id === id)!;
}

describe("method tree", () => {
  it("deduplicates branch papers and explores all categories of a paper", async () => {
    const onResearchBranch = vi.fn();
    const onOpenPaper = vi.fn();
    render(<MethodTreeView api={api()} onOpenPaper={onOpenPaper} onResearchBranch={onResearchBranch} />);
    const root = await screen.findByRole("region", { name: "视觉 Token" });
    expect(within(root).getByText("直接归类 1 篇 · 分支共 2 篇")).toBeInTheDocument();
    expect(within(root).getAllByRole("button", { name: "FastV" })).toHaveLength(1);
    fireEvent.click(within(root).getByRole("button", { name: "研究此分支" }));
    expect(onResearchBranch).toHaveBeenCalledWith(snapshot.papers.slice(0, 2), "视觉 Token");
    fireEvent.click(within(root).getByRole("button", { name: "Sparse VLM" }));
    const paper = screen.getByRole("region", { name: "Sparse VLM" });
    expect(within(paper).getByText("2 个所属分类")).toBeInTheDocument();
    fireEvent.click(within(paper).getByRole("button", { name: "打开 PDF" }));
    expect(onOpenPaper).toHaveBeenCalledWith(snapshot.papers[1]);
    fireEvent.click(within(paper).getByRole("button", { name: "视觉 Token › 注意力评分" }));
    expect(within(screen.getByRole("region", { name: "注意力评分" })).getByText(/直接归类 2 篇/)).toBeInTheDocument();
    const tree = screen.getByRole("complementary", { name: "分类目录" });
    expect(within(tree).getByRole("button", { name: "折叠 视觉 Token" })).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(within(tree).getByRole("button", { name: "折叠 视觉 Token" }));
    expect(within(tree).getByRole("button", { name: "展开 视觉 Token" })).toHaveAttribute("aria-expanded", "false");
  });

  it("edits and moves a category without offering itself as a parent", async () => {
    const client = api();
    client.updateNode = vi.fn(async () => ({
      ...snapshot, nodes: [node("root"), node("other"), { ...node("leaf"), name: "注意力剪枝", parent_id: "other" }],
    }));
    render(<MethodTreeView api={client} />);
    const root = await screen.findByRole("region", { name: "视觉 Token" });
    fireEvent.click(within(root).getByRole("button", { name: "注意力评分" }));
    fireEvent.click(screen.getByRole("button", { name: "编辑或移动" }));
    const parent = screen.getByLabelText("上级分类");
    expect(within(parent).queryByRole("option", { name: /注意力评分/ })).toBeNull();
    fireEvent.change(screen.getByLabelText("分类名称"), { target: { value: "注意力剪枝" } });
    fireEvent.change(parent, { target: { value: "other" } });
    fireEvent.click(screen.getByRole("button", { name: "保存分类" }));
    const edited = await screen.findByRole("region", { name: "注意力剪枝" });
    expect(client.updateNode).toHaveBeenCalledWith("leaf", { name: "注意力剪枝", description: "", parent_id: "other" });
    expect(within(edited).getByRole("navigation", { name: "分类路径" })).toHaveTextContent("结构稀疏");
  });

  it("shows the complete taxonomy, cross-category paper links, and a zoomable branch", async () => {
    render(<MethodTreeView api={api()} />);
    fireEvent.click(await screen.findByRole("button", { name: "图谱总览" }));
    const map = screen.getByRole("region", { name: "图谱总览" });
    expect(within(map).getByText("5 个节点 · 5 条关系")).toBeInTheDocument();
    expect(within(map).getAllByRole("button", { name: "Sparse VLM" })).toHaveLength(1);
    fireEvent.click(within(map).getByRole("button", { name: "放大图谱" }));
    expect(within(map).getByLabelText("图谱缩放比例")).toHaveTextContent("105%");
    fireEvent.click(within(map).getByRole("button", { name: "Sparse VLM" }));
    expect(screen.getByRole("region", { name: "Sparse VLM" })).toHaveTextContent("2 个所属分类");
    fireEvent.click(within(map).getByRole("button", { name: "视觉 Token" }));
    fireEvent.click(within(map).getByRole("button", { name: "聚焦所选分支" }));
    expect(within(map).queryByRole("button", { name: "结构稀疏" })).toBeNull();
    fireEvent.click(within(map).getByRole("button", { name: "显示论文节点" }));
    expect(within(map).getByText("2 个节点 · 1 条关系")).toBeInTheDocument();
  });

  it("assigns an unclassified paper and applies only explicitly checked suggestions", async () => {
    const client = api();
    client.setMembership = vi.fn(async () => ({
      ...snapshot, nodes: [{ ...node("root"), paper_ids: ["p1", "p3"] }, node("leaf"), node("other")], unassigned_paper_ids: [],
    }));
    client.suggest = vi.fn(async () => ({
      paper_count: 3, card_count: 2, classified_count: 2, mechanism_count: 1, coarse_count: 1,
      unclassified_paper_ids: ["p3"], no_card_paper_ids: ["p3"], assignments: [
        { id: "s1", paper_id: "p1", path: ["视觉 Token", "初期剪枝"], evidence: { field: "method", quote: "We prune tokens.", page: 4 } },
        { id: "s2", paper_id: "p2", path: ["结构稀疏"], evidence: { field: "method", quote: "We merge features." } },
      ],
    }));
    client.applySuggestions = vi.fn(async () => snapshot);
    render(<MethodTreeView api={client} />);
    const tree = await screen.findByRole("complementary", { name: "分类目录" });
    fireEvent.click(within(tree).getByRole("button", { name: /未分类论文/ }));
    const unassigned = screen.getByRole("region", { name: "未分类论文" });
    fireEvent.click(within(unassigned).getByRole("button", { name: "Unsorted Paper" }));
    const paper = screen.getByRole("region", { name: "Unsorted Paper" });
    const form = within(paper).getByText("加入其他分类").closest("details")!;
    form.open = true;
    fireEvent.change(within(paper).getByLabelText("选择归类对象"), { target: { value: "root" } });
    fireEvent.click(within(paper).getByRole("button", { name: "添加归类" }));
    expect(await within(paper).findByText("1 个所属分类")).toBeInTheDocument();
    expect(client.setMembership).toHaveBeenCalledWith("root", "p3", true);
    fireEvent.click(screen.getByRole("button", { name: "从最新论文卡生成分类建议" }));
    const panel = await screen.findByRole("region", { name: "分类建议" });
    expect(within(panel).getByRole("button", { name: "应用已选建议（0）" })).toBeDisabled();
    expect(within(panel).getByText("We prune tokens.")).toBeInTheDocument();
    expect(within(panel).getByText(/2 篇已有论文卡/)).toBeInTheDocument();
    expect(within(panel).getByText("细分类 1 篇 · 仅匹配大类 1 篇")).toBeInTheDocument();
    expect(within(panel).getByText("暂无论文卡")).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole("checkbox", { name: /FastV/ }));
    fireEvent.click(within(panel).getByRole("button", { name: "应用已选建议（1）" }));
    expect(await screen.findByText("已应用选中的分类建议。")).toBeInTheDocument();
    expect(client.applySuggestions).toHaveBeenCalledWith(["s1"]);
  });
});
