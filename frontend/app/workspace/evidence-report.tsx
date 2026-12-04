"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

import {
  apiBase, budgetKinds, errorMessage, fieldLabels, latencyScopes, missingReasons, request, versionPath,
} from "./api";
import type { Cell, FieldId, Report, ReportPaper, ReviewEdit } from "./api";
import styles from "./workspace.module.css";

const alignments = {
  comparable: "口径可比",
  different_conditions: "条件不同",
  insufficient_evidence: "证据不足",
};

const comparisonDetails: Record<string, string> = {
  ...fieldLabels,
  budget_kind: "预算统计口径",
  pending_review: "待人工复核",
};

const fields = Object.keys(fieldLabels) as FieldId[];

function blockerLabel(blocker: string): string {
  const [kind, field] = blocker.split(":");
  if (!field) return comparisonDetails[kind] ?? kind;
  return (kind === "missing" ? "缺少" : "不同的") + " " + (comparisonDetails[field] ?? field);
}

function checklistAction(blocker: string): string {
  if (blocker === "pending_review") return "核对报告中的字段及 PDF 引文，再确认报告。";
  const [kind, field] = blocker.split(":");
  const label = comparisonDetails[field] ?? field;
  if (kind === "missing" && label) return "补查" + label + "，记录 PDF 页码与原文。";
  if (kind === "mismatch" && label) return "复现实验时统一" + label + "后再比较。";
  return blockerLabel(blocker);
}

function SelectInterpretation({ field, observation }: { field: FieldId; observation: ReviewEdit["observation"] }) {
  if (field !== "budget" && field !== "latency_scope") return null;
  const isBudget = field === "budget";
  const name = isBudget ? "budget_kind" : "latency_scope";
  return (
    <label>
      统计口径
      <select name={name} defaultValue={observation?.[name] ?? ""}>
        <option value="">未确认</option>
        {Object.entries(isBudget ? budgetKinds : latencyScopes).map(([value, label]) => (
          <option key={value} value={value}>{label}</option>
        ))}
      </select>
    </label>
  );
}

function EvidenceDialog({
  projectId, paper, field, draft, edit, onEdit, onClose,
}: {
  projectId: string;
  paper: ReportPaper;
  field: FieldId;
  draft: boolean;
  edit?: ReviewEdit;
  onEdit: (edit: ReviewEdit | null) => void;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cell = paper.fields[field];
  const cited = cell && cell.status !== "missing" ? cell : null;
  const source = edit ? edit.observation : cited && { ...cited, page: cited.evidence.page, quote: cited.evidence.quote };
  const [pageNumber, setPageNumber] = useState<number | "">(source?.page ?? "");
  const [pageText, setPageText] = useState<{ page: number; text: string }>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const versionUrl = versionPath(projectId, paper.version.id);
  const activePage = typeof pageNumber === "number" && pageNumber >= 1 && pageNumber <= paper.version.page_count && Number.isInteger(pageNumber);

  useEffect(() => {
    if (dialogRef.current && !dialogRef.current.open) dialogRef.current.showModal();
  }, []);

  async function readPage() {
    if (typeof pageNumber !== "number" || !activePage) return;
    const currentPage = pageNumber;
    setLoading(true);
    setError("");
    try {
      const page = await request<{ text: string }>(versionUrl + "/pages/" + currentPage);
      setPageText({ page: currentPage, text: page.text });
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setLoading(false);
    }
  }

  function queueEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = String(data.get("value") ?? "").trim();
    const quote = String(data.get("quote") ?? "").trim();
    if (!activePage || typeof pageNumber !== "number" || !value || quote.length < 12) {
      setError("请输入原页页码、字段值和至少 12 个字符的原文摘录。");
      return;
    }
    onEdit({
      version_id: paper.version.id,
      field_id: field,
      observation: {
        field_id: field,
        page: pageNumber,
        value,
        quote,
        budget_kind: (data.get("budget_kind") || null) as keyof typeof budgetKinds | null,
        latency_scope: (data.get("latency_scope") || null) as keyof typeof latencyScopes | null,
      },
    });
  }

  return (
    <dialog className={styles.dialog} ref={dialogRef} aria-labelledby="evidence-title" onClose={onClose}>
      <header className={styles.sectionTop}>
        <h3 id="evidence-title">{fieldLabels[field]}</h3>
        <button type="button" onClick={() => dialogRef.current?.close()}>关闭</button>
      </header>
      <p className={styles.help}>{paper.version.title}</p>
      {source ? (
        <blockquote className={styles.quote}>
          <span className={styles.help}>PDF 第 {source.page} 页</span>
          <p>{source.quote}</p>
        </blockquote>
      ) : <p className={styles.help}>此字段缺少可引用的原文证据。</p>}
      <div className={styles.actions}>
        <a className={styles.button} href={apiBase() + versionUrl + "/pdf" + (activePage ? "#page=" + pageNumber : "")}
          target="_blank" rel="noreferrer">
          {activePage ? "打开 PDF 第 " + pageNumber + " 页 ↗" : "打开论文 PDF ↗"}
        </a>
        {activePage && <button type="button" onClick={readPage} disabled={loading}>{loading ? "加载中…" : "查看提取全文"}</button>}
      </div>
      {pageText && pageText.page === pageNumber && <pre className={styles.pageText}>{pageText.text || "此页没有可提取的文本。"}</pre>}
      {draft && (
        <form className={styles.editForm} onSubmit={queueEdit}>
          <h4>修正证据字段</h4>
          <div className={styles.formRow}>
            <label>
              PDF 页码
              <input type="number" min="1" max={paper.version.page_count} value={pageNumber} required
                onChange={(event) => setPageNumber(event.currentTarget.value ? event.currentTarget.valueAsNumber : "")} />
            </label>
            <SelectInterpretation field={field} observation={source && {
              field_id: field, page: source.page, quote: source.quote, value: source.value,
              budget_kind: source.budget_kind, latency_scope: source.latency_scope,
            }} />
          </div>
          <label>字段值<input name="value" required maxLength={240} defaultValue={source?.value ?? ""} /></label>
          <label>原文摘录<textarea name="quote" required minLength={12} maxLength={640} rows={3} defaultValue={source?.quote ?? ""} /></label>
          <p className={styles.help}>字段值应出现在摘录中。确认报告时，后端会将摘录与该页原文核对。</p>
          <div className={styles.actions}>
            <button className={styles.primary} type="submit">暂存更正</button>
            {cited && (!edit || edit.observation) && (
              <button type="button" onClick={() => onEdit({ version_id: paper.version.id, field_id: field, observation: null })}>标记为缺证</button>
            )}
            {edit && <button type="button" onClick={() => onEdit(null)}>撤销暂存</button>}
          </div>
        </form>
      )}
      {error && <p className={styles.error} role="alert">{error}</p>}
    </dialog>
  );
}

export function EvidenceReport({
  projectId, report, draft, edits, onEdit,
}: {
  projectId: string;
  report: Report;
  draft: boolean;
  edits: ReviewEdit[];
  onEdit: (version: string, field: FieldId, edit: ReviewEdit | null) => void;
}) {
  const [selected, setSelected] = useState<{ paper: ReportPaper; field: FieldId }>();
  const [matrixPage, setMatrixPage] = useState(0);
  const visibleFields = fields.filter((field) => report.papers.some((paper) => field in paper.fields));
  const matrixPapers = report.papers.slice(matrixPage * 4, matrixPage * 4 + 4);
  const matrixPages = Math.ceil(report.papers.length / 4);
  const paperLabel = new Map(report.papers.map((paper, index) => [paper.version.id, "论文 " + (index + 1)]));
  const comparisons = report.research?.comparison_checks ?? report.comparisons;
  const checklist = new Map<string, Set<string>>();
  for (const comparison of comparisons) {
    const pair = paperLabel.get(comparison.left) + " 与 " + paperLabel.get(comparison.right);
    for (const blocker of comparison.blockers) {
      const key = checklistAction(blocker);
      const references = checklist.get(key) ?? new Set<string>();
      references.add(pair + " · " + fieldLabels[comparison.metric]);
      checklist.set(key, references);
    }
  }
  return (
    <>
      {matrixPages > 1 && (
        <div className={styles.matrixToolbar}>
          <label>对比矩阵论文组
            <select value={matrixPage} onChange={(event) => setMatrixPage(Number(event.currentTarget.value))}>
              {Array.from({ length: matrixPages }, (_, index) => (
                <option key={index} value={index}>论文 {index * 4 + 1}–{Math.min(index * 4 + 4, report.papers.length)}</option>
              ))}
            </select>
          </label>
        </div>
      )}
      <div className={styles.tableWrap} tabIndex={0} aria-label="可横向滚动的证据表">
        <table className={styles.evidenceTable}>
          <caption className={styles.screenReader}>论文证据对比矩阵</caption>
          <thead><tr>
            <th scope="col">证据字段</th>
            {matrixPapers.map((paper) => (
              <th scope="col" key={paper.version.id}>
                <span className={styles.help}>{paperLabel.get(paper.version.id)}</span>
                <span className={styles.columnTitle}>{paper.version.title}</span>
              </th>
            ))}
          </tr></thead>
          <tbody>{visibleFields.map((field) => (
            <tr key={field}>
              <th scope="row">{fieldLabels[field]}</th>
              {matrixPapers.map((paper) => {
                const cell: Cell | undefined = paper.fields[field];
                const edit = edits.find((item) => item.version_id === paper.version.id && item.field_id === field);
                const known = cell && cell.status !== "missing" ? cell : null;
                const value = edit ? edit.observation?.value : known?.value;
                const qualifier = edit ? edit.observation : known;
                const page = edit ? edit.observation?.page : known?.evidence.page;
                return (
                  <td key={paper.version.id}>
                    {value ? <strong>{value}</strong> : <span className={styles.help}>缺少证据</span>}
                    {qualifier?.budget_kind && <span className={styles.cellDetail}>{budgetKinds[qualifier.budget_kind]}</span>}
                    {qualifier?.latency_scope && <span className={styles.cellDetail}>{latencyScopes[qualifier.latency_scope]}</span>}
                    {edit && <span className={styles.cellDetail}>暂存更正</span>}
                    {cell?.status === "missing" && !edit && <span className={styles.cellDetail}>{missingReasons[cell.reason] ?? cell.reason}</span>}
                    {(draft || page) && (
                      <button type="button" className={styles.textButton} onClick={() => setSelected({ paper, field })}
                        aria-label={paperLabel.get(paper.version.id) + " " + fieldLabels[field] + (page ? "，查看第 " + page + " 页证据" : "，补充证据")}>
                        {page ? "第 " + page + " 页证据 ↗" : "补充证据"}
                      </button>
                    )}
                  </td>
                );
              })}
            </tr>
          ))}</tbody>
        </table>
      </div>
      {comparisons.length > 0 && (
        <section className={styles.comparisons} aria-labelledby="comparability-title">
          <h3 id="comparability-title">实验口径对比</h3>
          <div className={styles.comparisonGrid}>
            {comparisons.map((item) => (
              <div className={styles.comparison} key={[item.metric, item.left, item.right].join("/")}>
                <span className={styles.help}>{paperLabel.get(item.left)} 与 {paperLabel.get(item.right)}</span>
                <strong>{fieldLabels[item.metric]}</strong>
                <span className={styles.pill} data-status={item.alignment}>{alignments[item.alignment]}</span>
                {item.blockers.length > 0 && <small>{item.blockers.map(blockerLabel).join("、")}</small>}
              </div>
            ))}
          </div>
          {checklist.size > 0 && (
            <details className={styles.trace}>
              <summary>复现核对清单（{checklist.size}）</summary>
              <ol>{Array.from(checklist, ([action, references]) => (
                <li key={action}>
                  <span><strong>{action}</strong><small>{Array.from(references).join("、")}</small></span>
                </li>
              ))}</ol>
            </details>
          )}
        </section>
      )}
      {selected && (
        <EvidenceDialog
          projectId={projectId}
          paper={selected.paper}
          field={selected.field}
          draft={draft}
          edit={edits.find((item) => item.version_id === selected.paper.version.id && item.field_id === selected.field)}
          onClose={() => setSelected(undefined)}
          onEdit={(edit) => {
            onEdit(selected.paper.version.id, selected.field, edit);
            setSelected(undefined);
          }}
        />
      )}
    </>
  );
}
