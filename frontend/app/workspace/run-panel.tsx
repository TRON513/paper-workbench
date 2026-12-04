"use client";

import { useEffect, useRef, useState } from "react";

import {
  apiBase, ApiError, errorMessage, fieldLabels, jsonOptions, projectPath, request, runStatuses, skills,
} from "./api";
import type { FieldId, PaperVersion, Report, ReviewEdit, Run, RunStatus, Trace } from "./api";
import { EvidenceReport } from "./evidence-report";
import { modelDisplay } from "./model-choice";
import { ResearchBrief } from "./research-brief";
import { VerificationSummary } from "./verification-summary";
import styles from "./workspace.module.css";

const eventLabels: Record<string, string> = {
  "run.queued": "任务入队",
  "plan.created": "生成执行计划",
  "run.started": "后台任务开始",
  "run.resumed": "后台任务接管",
  "run.failed": "任务失败",
  "run.cancelled": "任务已取消",
  "step.started": "执行步骤",
  "step.completed": "完成步骤",
  "tool.call": "调用工具",
  "tool.result": "工具返回",
  "tool.error": "工具报错",
  "model.turn": "模型响应",
  "model.retry": "重试模型调用",
  "research.stage": "综合阶段",
  "budget.exhausted": "调用达到预算",
  "plan.follow_up": "安排补查",
  "evidence.rejected": "引用未通过原文校验",
  "context.compacted": "压缩上下文",
  "report.ready": "生成待复核报告",
  "review.confirmed": "确认报告修订版",
  "review.follow_up": "提交人工补查",
};

const traceKeys: Record<string, string> = {
  name: "工具", arguments: "参数", pages: "PDF 页码", chars: "字符数", context_chars: "上下文字符数",
  retrieval: "检索", fields: "字段", reason: "原因", query: "检索词", attempt: "尝试",
  before_chars: "压缩前字符数", after_chars: "压缩后字符数", groups_archived: "已归档的交互组",
  role: "阶段", status: "状态", message: "详情", revision: "修订", note: "复核说明", input_tokens: "输入 Token", output_tokens: "输出 Token",
};

const traceValues: Record<string, string> = {
  search_passages: "检索论文原文",
  read_pdf_page: "读取 PDF 页",
  synthesizer: "跨论文综合",
  evidence_auditor: "引文审计",
  reviser: "复核修订",
  finalizer: "整理报告",
  narrative_writer: "综述撰写",
  running: "执行中",
  completed: "完成",
  skipped: "已跳过",
  offline: "离线规则",
  fallback: "回退",
  generated: "已生成",
  partial: "部分完成",
  unavailable: "未生成",
  keyword: "关键词",
  hybrid: "混合检索",
  "keyword_fallback:vector_unconfigured": "关键词（向量服务未配置）",
  verification_source_unavailable: "无法读取引用对应的 PDF 原文，校验未完成。",
};

type Revision = { revision: number; review_state: "draft" | "confirmed" };
type Feedback = { changes: Array<{ version_id: string; field_id: FieldId; operation: string }> };

function traceValue(value: unknown): string {
  if (Array.isArray(value)) return value.map(traceValue).join("、");
  const name = String(value);
  if (name.startsWith("keyword_fallback:") && !traceValues[name]) return "关键词（向量检索暂不可用）";
  return traceValues[name] ?? fieldLabels[name as FieldId] ?? name;
}

function traceText(event: Trace, titles: Map<string, string>): string {
  const details: string[] = [];
  const paper = event.payload.version_id;
  if (typeof paper === "string" && titles.has(paper)) details.push(titles.get(paper)!);
  if (event.payload.step_id === "verify") details.push("PDF 引用校验");
  for (const [key, label] of Object.entries(traceKeys)) {
    const value = event.payload[key];
    if (value != null && (!Array.isArray(value) || value.length)) {
      details.push(label + " · " + traceValue(value));
    }
  }
  return details.join(" ｜ ");
}

export function StatusPill({ status }: { status: RunStatus }) {
  return <span className={styles.pill} data-status={status}>{runStatuses[status]}</span>;
}

export function RunPanel({
  projectId, runId, versions, onStatus, onRegenerateSurvey,
}: {
  projectId: string;
  runId: string;
  versions: PaperVersion[];
  onStatus: (status: RunStatus) => void;
  onRegenerateSurvey?: (question: string, versionIds: string[]) => void;
}) {
  const url = projectPath(projectId) + "/runs/" + encodeURIComponent(runId);
  const cursor = useRef(0);
  const [run, setRun] = useState<Run>();
  const [latestReport, setLatestReport] = useState<Report>();
  const [archivedReport, setArchivedReport] = useState<Report>();
  const [revisions, setRevisions] = useState<Revision[]>([]);
  const [feedback, setFeedback] = useState<Feedback>();
  const [trace, setTrace] = useState<Trace[]>([]);
  const [showAll, setShowAll] = useState(false);
  const [connection, setConnection] = useState<"opening" | "live" | "reconnecting" | "done">("opening");
  const [cycle, setCycle] = useState(0);
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState("");
  const [edits, setEdits] = useState<ReviewEdit[]>([]);
  const [reviewRevision, setReviewRevision] = useState<number>();
  const [followUpPapers, setFollowUpPapers] = useState<string[]>([]);
  const [followUpFields, setFollowUpFields] = useState<FieldId[]>([]);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    let timer: number | undefined;
    let poll: number | undefined;
    let snapshotNumber = 0;
    let source: EventSource | undefined;
    let streamLive = false;

    async function loadSnapshot() {
      const number = ++snapshotNumber;
      try {
        const detail = await request<Run>(url, options);
        if (options.signal.aborted || number !== snapshotNumber) return;
        setRun(detail);
        onStatus(detail.status);
        const hasCurrentReport = detail.status === "awaiting_review" || detail.status === "completed";
        const hasReport = detail.report_revision === undefined
          ? hasCurrentReport || detail.generation > 1 : detail.report_revision !== null;
        if (hasReport) {
          const [report, history] = await Promise.all([
            request<Report>(url + "/report", options).catch((failure) => {
              if (!hasCurrentReport && failure instanceof ApiError && failure.status === 404) return undefined;
              throw failure;
            }),
            request<Revision[]>(url + "/revisions", options).catch(() => []),
          ]);
          if (options.signal.aborted || number !== snapshotNumber) return;
          setLatestReport(report);
          setRevisions(history);
        }
        setError("");
        return detail.status;
      } catch (failure) {
        if (!options.signal.aborted && number === snapshotNumber) setError(errorMessage(failure));
      }
    }

    setConnection("opening");
    function schedulePoll() {
      window.clearTimeout(poll);
      poll = window.setTimeout(async () => {
        const status = await loadSnapshot();
        if (options.signal.aborted || streamLive) return;
        if (!status || status === "queued" || status === "running") schedulePoll();
        else {
          source?.close();
          setConnection("done");
        }
      }, 2500);
    }

    void loadSnapshot().then((status) => {
      if (options.signal.aborted || !status) return;
      if (typeof EventSource === "undefined") {
        setConnection("reconnecting");
        schedulePoll();
        return;
      }
      source = new EventSource(apiBase() + url + "/events?after=" + cursor.current);
      source.onopen = () => {
        streamLive = true;
        window.clearTimeout(poll);
        setConnection("live");
        void loadSnapshot();
      };
      source.onerror = () => {
        streamLive = false;
        setConnection("reconnecting");
        schedulePoll();
      };
      source.addEventListener("trace", (message: MessageEvent<string>) => {
        const entry: Trace = JSON.parse(message.data);
        if (entry.seq <= cursor.current) return;
        cursor.current = entry.seq;
        setTrace((previous) => [...previous, entry]);
        if (/^(run|step|report|review)\./.test(entry.type)) {
          window.clearTimeout(timer);
          timer = window.setTimeout(() => void loadSnapshot(), 160);
        }
      });
      source.addEventListener("done", () => {
        source?.close();
        window.clearTimeout(timer);
        window.clearTimeout(poll);
        setConnection("done");
        void loadSnapshot();
      });
    });

    return () => {
      source?.close();
      controller.abort();
      window.clearTimeout(timer);
      window.clearTimeout(poll);
    };
  }, [cycle, onStatus, url]);

  const report = archivedReport ?? latestReport;
  const latestRevision = latestReport?.revision;
  useEffect(() => {
    if (reviewRevision === undefined || latestRevision === undefined || reviewRevision === latestRevision) return;
    setEdits([]);
    setNote("");
    setReviewRevision(undefined);
    setFollowUpPapers([]);
    setFollowUpFields([]);
    setActionError("新一版报告已到达，之前的暂存更正已清除。");
  }, [latestRevision, reviewRevision]);
  const confirmedRevision = report?.review_state === "confirmed" ? report.revision : null;
  useEffect(() => {
    setFeedback(undefined);
    if (!confirmedRevision) return;
    const controller = new AbortController();
    request<Feedback>(url + "/feedback?revision=" + confirmedRevision, { signal: controller.signal })
      .then(setFeedback).catch(() => undefined);
    return () => controller.abort();
  }, [confirmedRevision, url]);

  const titles = new Map(versions.map((item) => [item.id, item.title]));
  const draft = run?.status === "awaiting_review" && report?.review_state === "draft" && !archivedReport;
  const active = run?.status === "queued" || run?.status === "running";
  const runModel = run && (run.request.mode === "offline"
    ? "离线规则" : modelDisplay(run.model_label, run.request.model_profile));
  const availableFollowUpFields = (Object.keys(fieldLabels) as FieldId[])
    .filter((field) => report?.papers.some((paper) => field in paper.fields));

  async function submitReview(decision: "confirm" | "follow_up") {
    if (!latestReport || !draft || saving) return;
    if (reviewRevision !== undefined && reviewRevision !== latestReport.revision) {
      setActionError("报告已更新，请打开最新版本重新核对后提交。");
      return;
    }
    setSaving(true);
    setActionError("");
    try {
      const result = await request<{ status: RunStatus }>(url + "/review", jsonOptions("POST", {
        expected_revision: latestReport.revision,
        decision,
        edits: decision === "confirm" ? edits : [],
        note: note.trim(),
        ...(decision === "follow_up" && (followUpPapers.length || followUpFields.length) ? {
          follow_up_scope: {
            ...(followUpPapers.length ? { version_ids: followUpPapers } : {}),
            ...(followUpFields.length ? { fields: followUpFields } : {}),
          },
        } : {}),
      }));
      setRun((previous) => previous && { ...previous, status: result.status });
      onStatus(result.status);
      setEdits([]);
      setNote("");
      setReviewRevision(undefined);
      setFollowUpPapers([]);
      setFollowUpFields([]);
      setCycle((count) => count + 1);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409) {
        setEdits([]);
        setNote("");
        setReviewRevision(undefined);
        setFollowUpPapers([]);
        setFollowUpFields([]);
        setActionError("报告状态已变化，暂存更正已清除。请核对新版本后重新提交。");
      } else setActionError(errorMessage(failure));
      setCycle((count) => count + 1);
    } finally {
      setSaving(false);
    }
  }

  async function cancelRun() {
    setSaving(true);
    setActionError("");
    try {
      const result = await request<Run>(url + "/cancel", { method: "POST" });
      setRun(result);
      onStatus(result.status);
    } catch (failure) {
      setActionError(errorMessage(failure));
      setCycle((count) => count + 1);
    } finally {
      setSaving(false);
    }
  }

  async function selectRevision(revision: string) {
    setActionError("");
    if (!revision) {
      setArchivedReport(undefined);
      return;
    }
    setSaving(true);
    try {
      setArchivedReport(await request<Report>(url + "/report?revision=" + encodeURIComponent(revision)));
    } catch (failure) {
      setActionError(errorMessage(failure));
    } finally {
      setSaving(false);
    }
  }

  const diagnostics = (
      <section className={styles.panel} aria-labelledby="execution-title">
        <details className={styles.runDiagnostics} open={active || !report}>
        <summary id="execution-title">
        <span className={styles.runSummary}>
          <strong>执行轨迹</strong>
          {run && <StatusPill status={run.status} />}
        </span>
        </summary>
        {run && <>
          <p className={styles.runQuestion}>{run.request.question}</p>
          <div className={styles.runFacts}>
            <span>{skills[run.request.skill] ?? "研究任务"}</span>
            <span>{runModel}</span>
            <span>{run.request.retrieval === "keyword" ? "关键词检索" : "混合检索"}</span>
            <span>{run.usage.tool_calls} 次工具调用</span>
            {run.request.mode === "model" && <span>{run.usage.model_calls} 次模型调用 · {run.usage.input_tokens + run.usage.output_tokens} Token</span>}
            {run.generation > 1 && <span>第 {run.generation} 轮</span>}
          </div>
          <ol className={styles.steps} aria-label="执行计划">
            {run.steps.map((step) => (
              <li key={step.step_id}>
                <span className={styles.stepIndicator} data-status={step.status} aria-hidden="true" />
                <span>{step.kind === "collect"
                  ? "取证 · " + (titles.get(step.version_id ?? "") ?? "论文版本")
                  : step.kind === "verify" ? "校验 PDF 原文引用"
                  : step.kind === "audit" ? "审计引文和报告"
                  : run.request.skill === "vlm_token_pruning" ? "整理证据并检查可比性" : "整理证据与研究报告"}</span>
                <small>{step.status === "completed" ? "完成" : step.status === "running" ? "执行中" : "待执行"}</small>
              </li>
            ))}
          </ol>
          {run.status === "queued" && <p className={styles.help}>正在等待独立的 Worker 领取任务。</p>}
          {run.error && <p role="alert" className={styles.error}>{traceValues[run.error] ?? run.error}</p>}
        </>}
        {error && <p role="alert" className={styles.error}>{error}</p>}
        <div className={styles.actions}>
          {active && <button type="button" onClick={cancelRun} disabled={saving}>取消执行</button>}
          {connection === "reconnecting" && <span className={styles.help} role="status">事件连接中断，正在通过接口更新状态。</span>}
          {error && <button type="button" onClick={() => setCycle((count) => count + 1)}>重新读取任务</button>}
        </div>
        <details className={styles.trace}>
          <summary>事件日志（{trace.length}）</summary>
          {trace.length ? (
            <ol>
              {(showAll ? trace : trace.slice(-40)).map((event) => (
                <li key={event.seq}>
                  <span className={styles.eventNumber}>{event.seq}</span>
                  <span>
                    <strong>{eventLabels[event.type] ?? event.type}</strong>
                    <small>{traceText(event, titles)}</small>
                  </span>
                </li>
              ))}
            </ol>
          ) : <p className={styles.help}>等待任务事件。</p>}
          {trace.length > 40 && (
            <button type="button" onClick={() => setShowAll(!showAll)}>{showAll ? "仅查看最近 40 条" : "查看所有事件"}</button>
          )}
        </details>
        </details>
      </section>
  );

  return (
    <>
      {(!report || active) && diagnostics}
      {report && (
        <section className={styles.panel} aria-labelledby="report-title">
          <header className={styles.sectionTop}>
            <h2 id="report-title">证据报告</h2>
            {run && <StatusPill status={run.status} />}
            {revisions.length > 1 ? (
              <label className={styles.inlineLabel}>
                报告版本
                <select value={archivedReport?.revision ?? ""} onChange={(event) => void selectRevision(event.currentTarget.value)} disabled={saving}>
                  <option value="">最新版 · 第 {latestReport?.revision} 版</option>
                  {revisions.filter((item) => item.revision !== latestReport?.revision).map((item) => (
                    <option key={item.revision} value={item.revision}>
                      第 {item.revision} 版 · {item.review_state === "confirmed" ? "已确认" : "草稿"}
                    </option>
                  ))}
                </select>
              </label>
            ) : <span className={styles.help}>第 {report.revision} 版</span>}
          </header>
          {run && <div className={styles.reportContext}>
            <h3>{run.request.question}</h3>
            <p className={styles.help}>{skills[run.request.skill]} · {report.papers.length} 篇论文 · {runModel}</p>
          </div>}
          {report.follow_up && <p className={styles.reviewNote}>
            <strong>本轮补查</strong> <span>{report.follow_up.note}</span>
            {!!report.follow_up.scope.fields.length && <span> · {report.follow_up.scope.fields.map((field) => fieldLabels[field]).join("、")}</span>}
          </p>}
          {run && !draft && !archivedReport && (active || run.status === "cancelled" || run.status === "failed") &&
            <p className={styles.help}>当前显示最近一次保存的报告。</p>}
          {report.research && <ResearchBrief key={report.revision} projectId={projectId} brief={report.research} papers={report.papers}
            anchorPrefix={"brief-" + runId + "-" + report.revision}
            onRegenerate={run && report.research.kind === "field_survey" && onRegenerateSurvey
              ? () => onRegenerateSurvey(run.request.question, report.papers.map((paper) => paper.version.id))
              : undefined} />}
          {report.verification && <VerificationSummary verification={report.verification} papers={report.papers}
            sections={[...(report.research?.sections ?? []), ...(report.research?.narrative?.sections ?? [])]} />}
          {draft && <p className={styles.help}>核对字段与 PDF 原文。点选任意字段查看出处或暂存更正。</p>}
          <div className={styles.paperEvidence}>
            <details open={!report.research}>
              <summary>逐篇证据与更正</summary>
              <EvidenceReport key={report.revision} projectId={projectId} report={report} draft={draft} edits={draft ? edits : []}
                onEdit={(version, field, edit) => {
                  setReviewRevision(report.revision);
                  setEdits((previous) => [
                    ...previous.filter((item) => item.version_id !== version || item.field_id !== field), ...(edit ? [edit] : []),
                  ]);
                }} />
            </details>
          </div>
          {draft && (
            <div className={styles.reviewActions}>
              <label>复核说明或补查指令
                <textarea rows={3} placeholder="记录复核依据，或写下需要补查的实验条件。" value={note} maxLength={1000}
                  onChange={(event) => { setReviewRevision(report.revision); setNote(event.currentTarget.value); }} />
              </label>
              <details className={styles.reportControls}>
                <summary>限定补查范围</summary>
                <div className={styles.formRow}>
                  <label>补查论文
                    <select multiple value={followUpPapers} onChange={(event) => {
                      setReviewRevision(report.revision);
                      setFollowUpPapers(Array.from(event.currentTarget.selectedOptions, (option) => option.value));
                    }}>
                      {report.papers.map((paper) => <option key={paper.version.id} value={paper.version.id}>{paper.version.title}</option>)}
                    </select>
                  </label>
                  <label>补查字段
                    <select multiple value={followUpFields} onChange={(event) => {
                      setReviewRevision(report.revision);
                      setFollowUpFields(Array.from(event.currentTarget.selectedOptions, (option) => option.value as FieldId));
                    }}>
                      {availableFollowUpFields.map((field) => <option key={field} value={field}>{fieldLabels[field]}</option>)}
                    </select>
                  </label>
                </div>
                <p className={styles.help}>清空选择时沿用当前报告范围。</p>
              </details>
              <div className={styles.actions}>
                <button type="button" className={styles.primary} onClick={() => void submitReview("confirm")} disabled={saving}>
                  {edits.length ? "确认报告并保存 " + edits.length + " 处更正" : "确认复核"}
                </button>
                <button type="button" onClick={() => void submitReview("follow_up")} disabled={saving || !note.trim() || edits.length > 0}>
                  提交补查
                </button>
              </div>
              {edits.length > 0 && <p className={styles.help}>提交补查前，请确认报告或撤销暂存更正。</p>}
            </div>
          )}
          {report.review_note && <p className={styles.reviewNote}><strong>复核记录</strong> <span>{report.review_note}</span></p>}
          <div className={styles.actions}>
            {report.review_state === "draft" ? (
              <a className={styles.button} href={apiBase() + url + "/export/md?revision=" + report.revision + "&draft=true"}>
                下载 Markdown 草稿
              </a>
            ) : (
              <>
                <a className={styles.button} href={apiBase() + url + "/export/md?revision=" + report.revision}>下载 Markdown</a>
                <a className={styles.button} href={apiBase() + url + "/export/yaml?revision=" + report.revision}>下载 YAML</a>
              </>
            )}
          </div>
          {!!feedback?.changes.length && (
            <details className={styles.trace}>
              <summary>复核更正记录（{feedback.changes.length}）</summary>
              <ul>{feedback.changes.map((change) => (
                <li key={change.version_id + "/" + change.field_id}>
                  <span>{titles.get(change.version_id)} · {fieldLabels[change.field_id]}</span>
                </li>
              ))}</ul>
            </details>
          )}
        </section>
      )}
      {report && !active && diagnostics}
      {actionError && <p role="alert" className={styles.error}>{actionError}</p>}
    </>
  );
}
