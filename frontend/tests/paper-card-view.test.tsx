import { fireEvent, render, screen, within } from "@testing-library/react";

import { PaperCardView, type PaperCard } from "../app/workspace/paper-card-view";

const source = {
  page: 3,
  quote: "The method ranks visual tokens before compression.",
  pdf_path: "/api/v1/projects/project/versions/version/pdf#page=3",
};
const draft = "方法先给视觉 Token 评分，再按评分选择要保留的 Token。";
const card: PaperCard = {
  id: "card", version_id: "version", paper_id: "paper", title: "Visual Token Pruning",
  status: "generated", fields: [], topics: [], scanned_pages: 15, model_pages: [3],
};

describe("paper card detail", () => {
  function showCard(value: PaperCard, reanalyze = vi.fn()) {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json(value)));
    render(<PaperCardView base="/paper-cards" projectId="project" cardId="card" close={() => {}} reanalyze={reanalyze} />);
    return reanalyze;
  }

  it("shows model analysis once and collapses deduplicated original excerpts", async () => {
    showCard({
      ...card,
      fields: [
        { field: "method", text: draft, evidence: [source], status: "model_draft" },
        { field: "method", text: source.quote, evidence: [source], status: "source_verified" },
        { field: "method", text: source.quote, evidence: [source], status: "model_draft" },
        {
          field: "method", text: "A table excerpt is available.",
          evidence: [{ ...source, quote: "Original passage with a layout issue." }], status: "needs_review",
        },
      ],
    });
    const method = await screen.findByRole("region", { name: "方法详解" });
    expect(screen.getAllByRole("heading", { name: "方法详解" })).toHaveLength(1);
    expect(within(method).getByText(draft)).toBeInTheDocument();
    expect(within(method).getAllByText(source.quote)).toHaveLength(1);
    expect(within(method).getByText(source.quote).tagName).toBe("BLOCKQUOTE");
    const disclosure = within(method).getByText("原文证据（2）").closest("details")!;
    expect(disclosure).not.toHaveAttribute("open");
    expect(within(method).getByText(/排版待核/)).toBeInTheDocument();
    disclosure.open = true;
    expect(within(method).getAllByRole("link", { name: "PDF 第 3 页" })[0]).toHaveAttribute(
      "href", "http://localhost:8000" + source.pdf_path,
    );
  });

  it("shows the evidence-only state and can start model analysis for the specific version", async () => {
    const reanalyze = showCard({
      ...card,
      status: "evidence_only", model_pages: [],
      fields: [{ field: "method", text: source.quote, evidence: [source], status: "source_verified" }],
    });
    const button = await screen.findByRole("button", { name: "用模型分析" });
    expect(screen.getByText("原文取证")).toBeInTheDocument();
    expect(screen.getByText(/当前卡片仅有原文证据/)).toBeInTheDocument();
    fireEvent.click(button);
    expect(reanalyze).toHaveBeenCalledWith("version", "Visual Token Pruning");
  });

  it("leads with the overview and lists available chapters in reading order", async () => {
    const paragraph = { text: draft, evidence: [source], status: "model_draft" };
    showCard({
      ...card,
      fields: [
        { ...paragraph, field: "limitations" },
        { ...paragraph, field: "contribution" },
        { ...paragraph, field: "experimental_measurement" },
        { ...paragraph, field: "experimental_setup" },
        { ...paragraph, field: "method" },
        { ...paragraph, field: "overview" },
        { ...paragraph, field: "problem" },
      ],
    });
    const overview = await screen.findByRole("region", { name: "一句话速读" });
    expect(within(overview).getByText(draft)).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "论文卡目录" });
    expect(within(nav).getAllByRole("link").map((link) => link.textContent)).toEqual([
      "一句话速读", "研究动机", "方法详解", "实验关键结果", "亮点与洞察", "局限与复现",
    ]);
    const experiments = screen.getByRole("region", { name: "实验关键结果" });
    expect(within(nav).getByRole("link", { name: "实验关键结果" })).toHaveAttribute("href", "#" + experiments.id);
    expect(within(experiments).getAllByRole("heading").map((heading) => heading.textContent)).toEqual([
      "实验关键结果", "实验设置", "实验结果",
    ]);
  });
});
