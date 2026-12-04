import { render, screen } from "@testing-library/react";

import { EvidenceReport } from "../app/workspace/evidence-report";
import type { Report, ReportPaper } from "../app/workspace/api";

describe("evidence report", () => {
  it("deduplicates checklist actions and identifies the metrics affected by each", () => {
    const first: ReportPaper = {
      version: {
        id: "first", paper_id: "first", title: "First paper", sha256: "abc", page_count: 1, searchable_pages: 1,
      },
      fields: { backbone: { status: "missing", reason: "removed_by_review" } },
    };
    const second: ReportPaper = {
      ...first, version: { ...first.version, id: "second", paper_id: "second", title: "Second paper" },
    };
    const issues = {
      left: first.version.id, right: second.version.id, alignment: "insufficient_evidence" as const,
      blockers: ["missing:backbone", "mismatch:budget_kind"], evidence_ids: [],
    };
    const report: Report = {
      revision: 1, review_state: "draft", papers: [first, second],
      comparisons: [{ ...issues, metric: "accuracy" }, { ...issues, metric: "latency" }],
    };
    render(<EvidenceReport projectId="test" report={report} draft={true} edits={[]} onEdit={vi.fn()} />);
    expect(screen.getByText("复现核对清单（2）")).toBeInTheDocument();
    const shared = screen.getAllByText("补查模型与权重，记录 PDF 页码与原文。");
    expect(shared).toHaveLength(1);
    expect(shared[0].parentElement).toHaveTextContent("论文 1 与 论文 2 · 精度指标、论文 1 与 论文 2 · 时延与加速");
    expect(screen.getByText("复现实验时统一预算统计口径后再比较。")).toBeInTheDocument();
  });
});
