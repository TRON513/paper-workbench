import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { apiBase, errorMessage, jsonOptions, projectPath, request } from "./api";
import type { Capabilities, ModelProfileId, PaperVersion } from "./api";
import { DeepResearchPapers } from "./deep-research-papers";
import { activeModelChoice, modelDisplay, ModelSelect } from "./model-choice";
import type { ModelChoice } from "./model-choice";
import { cardStatus, PaperCardView } from "./paper-card-view";
import type { PaperCard } from "./paper-card-view";
import { PdfPathLink } from "./pdf-link";
import { pollResearchTask } from "./research-polling";
import { useResource } from "./use-project-resource";
import { Trash2 } from "./workbench-icons";
import researchStyles from "./research.module.css";
import styles from "./workspace.module.css";

const statusNames = {
  queued: "排队中",
  running: "执行中",
  pausing: "正在暂停",
  paused: "已暂停",
  completed: "已完成",
  partial: "部分完成",
  cancelled: "已取消",
  failed: "失败",
} as const;
type TaskStatus = keyof typeof statusNames;
type TaskSummary = { id: string; question: string; status: TaskStatus; title?: string; archived_at?: number | null };
type TaskAction = "pause" | "resume" | "cancel";
type ModelProfile = ModelProfileId | "offline";
type ReportSource = { card_id: string; page: number; quote: string; pdf_path: string };
type MethodInventory = {
  scope_total: number;
  cards_total: number;
  classified_count: number;
  mechanism_count?: number;
  coarse_count?: number;
  unclassified_count: number;
  labels: Array<{ path: string[]; count: number; card_ids: string[] }>;
  papers: Array<{
    card_id: string;
    version_id: string;
    title: string;
    matches: Array<{ path: string[]; evidence: { quote: string; page: number | null; pdf_path: string | null } }>;
    analysis?: { text: string; sources: Array<Omit<ReportSource, "card_id">> } | null;
  }>;
  unclassified_ids: string[];
  missing: Array<{ version_id: string; title: string; error?: string | null }>;
};
export type DeepResearchDraft = { question: string; selectedOnly: boolean; modelChoice?: ModelChoice };
type Task = TaskSummary & {
  model_profile: ModelProfile;
  model_label?: string;
  model_calls?: number;
  saved_sections?: string[];
  progress: {
    total: number; completed: number; failed: number; reused: number;
    total_pages?: number; scanned_pages: number; model_pages: number;
  };
  result?: {
    sections: Array<{
      title: string; text: string; card_ids: string[]; status?: "model_draft" | "evidence_only";
      sources?: ReportSource[];
      paragraphs?: Array<{ text: string; sources: ReportSource[] }>;
      conditions?: Array<{ card_id: string; title: string; hardware: string; page: number; pdf_path: string }>;
    }>;
    topics: Array<{ label: string; count: number; card_ids: string[] }>;
    method_inventory?: MethodInventory;
    card_titles?: Record<string, string>;
    experiments?: Array<{
      card_id: string; title: string; excerpt: string; page: number; pdf_path: string; status: string;
      table?: string; header?: string; row?: string;
    }>;
    narrative_status: string;
    report_input_cards?: number;
  } | null;
  error?: string | null;
};

const pageSize = 20;

function isActive(status: TaskStatus) {
  return status === "queued" || status === "running";
}

function isTerminal(status: TaskStatus) {
  return status === "completed" || status === "partial" || status === "failed" || status === "cancelled";
}

function MethodInventoryPanel({ inventory, openCard, projectId }: {
  inventory: MethodInventory; openCard: (id: string) => void; projectId: string;
}) {
  function memberLabels(prefix: string[]) {
    return inventory.labels.filter(({ path }) =>
      path.length === prefix.length + 1 && prefix.every((name, index) => path[index] === name)
    );
  }
  function memberPapers(ids: string[]) {
    const inBranch = new Set(ids);
    return inventory.papers.filter(({ card_id }) => inBranch.has(card_id));
  }
  function paperList(papers: MethodInventory["papers"], prefix?: string[]) {
    return <ul className={styles.deepMembers}>
      {papers.map((paper) => {
        const matches = prefix
          ? paper.matches.filter(({ path }) => prefix.every((name, index) => path[index] === name))
          : paper.matches;
        return <li key={paper.card_id}>
          <button type="button" className={styles.textButton} onClick={() => openCard(paper.card_id)}>{paper.title}</button>
          {paper.analysis && <details>
            <summary>论文卡方法解读 · 模型草稿</summary>
            <p>{paper.analysis.text}</p>
            <ul className={styles.deepFieldSources}>
              {paper.analysis.sources.map((source, index) => <li key={source.pdf_path + "/" + index}>
                <PdfPathLink path={source.pdf_path} projectId={projectId} title={paper.title}>PDF 第 {source.page} 页</PdfPathLink>
              </li>)}
            </ul>
          </details>}
          {!!matches.length && <details>
            <summary>归类依据（{matches.length}）</summary>
            <ul className={styles.deepFieldSources}>
              {matches.map(({ path, evidence }) => <li key={path.join("/")}>
                <strong>{path.join(" / ")}</strong>
                {evidence.pdf_path ? <>
                  <blockquote className={styles.quote}>{evidence.quote}</blockquote>
                  <PdfPathLink path={evidence.pdf_path} projectId={projectId} title={paper.title}>PDF 第 {evidence.page} 页</PdfPathLink>
                </> : <small>论文题名</small>}
              </li>)}
            </ul>
          </details>}
        </li>;
      })}
    </ul>;
  }
  function branch(label: MethodInventory["labels"][number]) {
    const children = memberLabels(label.path);
    return <details key={label.path.join("/")} className={styles.deepTopic}>
      <summary>{label.path[label.path.length - 1]} · {label.count} 篇</summary>
      {children.length ? children.map(branch) : paperList(memberPapers(label.card_ids), label.path)}
    </details>;
  }
  return <section className={styles.panel} aria-labelledby="deep-method-inventory-title">
    <h2 id="deep-method-inventory-title">逐篇方法归类</h2>
    <p className={styles.help}>
      已检查 {inventory.cards_total} / {inventory.scope_total} 篇论文卡，{inventory.classified_count} 篇找到归类依据。
      {!!inventory.coarse_count && <> 其中 {inventory.coarse_count} 篇仅归入大类，具体路线待细分。</>}
      同一篇论文可以进入多个分支。
    </p>
    <div className={styles.deepTopicGrid}>
      {memberLabels([]).map(branch)}
      {inventory.unclassified_count > 0 && <details className={styles.deepTopic}>
        <summary>待归类 · {inventory.unclassified_count} 篇</summary>
        {paperList(memberPapers(inventory.unclassified_ids))}
      </details>}
      {!!inventory.missing.length && <details className={styles.deepTopic}>
        <summary>缺少论文卡 · {inventory.missing.length} 篇</summary>
        <ul className={styles.deepMembers}>
          {inventory.missing.map((paper) => <li key={paper.version_id}>{paper.title}</li>)}
        </ul>
      </details>}
    </div>
    {!!inventory.papers.length && <details>
      <summary>按论文浏览（{inventory.cards_total} 篇）</summary>
      {paperList(inventory.papers)}
    </details>}
  </section>;
}

function DeepResult({ result, openCard, exportUrl, projectId }: {
  result: NonNullable<Task["result"]>; openCard: (id: string) => void; exportUrl: string; projectId: string;
}) {
  function sourcesDisclosure(sources: ReportSource[]) {
    return <details>
      <summary>正文引用的原文（{sources.length}）</summary>
      <ul className={styles.deepFieldSources}>
        {sources.map((source, index) => (
          <li key={source.card_id + "/" + source.page + "/" + index}>
            <blockquote className={styles.quote}>{source.quote}</blockquote>
            <PdfPathLink path={source.pdf_path} projectId={projectId} title={result.card_titles?.[source.card_id]}>
              {result.card_titles?.[source.card_id] ?? "原文"} · PDF 第 {source.page} 页
            </PdfPathLink>
          </li>
        ))}
      </ul>
    </details>;
  }

  function cardButtons(ids: string[]) {
    return (
      <ul className={styles.deepMembers}>
        {ids.map((id, index) => <li key={id}><button type="button" className={styles.textButton} onClick={() => openCard(id)}>
          {result.card_titles?.[id] ?? "查看论文卡 " + (index + 1)}
        </button></li>)}
      </ul>
    );
  }

  return (
    <div className={styles.deepOutputs}>
      <section id="deep-report" className={`${styles.panel} ${researchStyles.report}`} aria-labelledby="deep-report-title">
        <div className={styles.sectionTop}>
          <h2 id="deep-report-title">研究报告</h2>
          <a className={styles.button} href={exportUrl} download>下载 Markdown</a>
        </div>
        {(result.narrative_status === "generated" || result.narrative_status === "partial") &&
          <p className={styles.help}>
            {!!result.report_input_cards && <>模型正文参考 {result.report_input_cards} 篇论文卡。 </>}
            模型草稿，关键归纳可展开原文复核。
          </p>}
        {result.narrative_status === "partial" &&
          <p className={styles.help}>已展示生成成功的章节，其余章节可重新分析。</p>}
        {result.narrative_status === "evidence_only" &&
          <p className={styles.help}>暂无 Agent 正文。可用模型分析本任务，或查阅主题地图和证据。</p>}
        {result.sections.length > 1 && <nav className={researchStyles.contents} aria-label="研究报告目录">
          {result.sections.map((section, index) => (
            <a key={index} href={`#deep-report-section-${index}`}>{section.title}</a>
          ))}
        </nav>}
        {result.sections.map((section, index) => (
          <section key={section.title + "/" + index} id={`deep-report-section-${index}`} className={styles.deepReportSection}>
            <h3>{section.title}</h3>
            {section.status === "evidence_only" || !section.text
              ? <p className={styles.help}>本节暂无 Agent 分析。</p>
              : section.paragraphs?.length
                ? section.paragraphs.map((paragraph, index) => <div key={index}>
                    <p>{paragraph.text}</p>
                    {!!paragraph.sources.length && sourcesDisclosure(paragraph.sources)}
                  </div>)
                : <p>{section.text}</p>}
            {!!section.conditions?.length && <details open={section.conditions.length <= 4}>
              <summary>原文报告的硬件（{section.conditions.length} 条）</summary>
              <ul className={styles.deepFieldSources}>
                {section.conditions.map((condition) => (
                  <li key={condition.card_id + "/" + condition.hardware}>
                    {condition.title} · {condition.hardware} ·{" "}
                    <PdfPathLink path={condition.pdf_path} projectId={projectId} title={condition.title}>PDF 第 {condition.page} 页</PdfPathLink>
                  </li>
                ))}
              </ul>
            </details>}
            {!section.paragraphs?.length && !!section.sources?.length && sourcesDisclosure(section.sources)}
            {section.card_ids.length > 0 && <details>
              <summary>引用论文卡（{section.card_ids.length}）</summary>
              {cardButtons(section.card_ids)}
            </details>}
          </section>
        ))}
      </section>
      {result.method_inventory && <MethodInventoryPanel inventory={result.method_inventory} openCard={openCard} projectId={projectId} />}
      <section className={styles.panel} aria-labelledby="deep-topics-title">
        <h2 id="deep-topics-title">{result.method_inventory ? "候选主题" : "主题地图"}</h2>
        {result.topics.length === 0 && <p className={styles.help}>当前任务暂无归类结果。</p>}
        <div className={styles.deepTopicGrid}>
          {result.topics.map((topic) => (
            <details key={topic.label} className={styles.deepTopic}>
              <summary>{topic.label} · {topic.count} 篇</summary>
              {cardButtons(topic.card_ids)}
            </details>
          ))}
        </div>
      </section>
      {!!result.experiments?.length && (
        <section className={styles.panel} aria-labelledby="deep-experiments-title">
          <h2 id="deep-experiments-title">实验证据</h2>
          <div className={styles.tableWrap}>
            <table className={styles.deepExperiments}>
              <thead><tr><th>论文</th><th>实验原文</th><th>出处</th></tr></thead>
              <tbody>
                {result.experiments.map((item, index) => (
                  <tr key={item.card_id + "/" + index}>
                    <td><button type="button" className={styles.textButton} onClick={() => openCard(item.card_id)}>{item.title}</button></td>
                    <td>
                      {item.table && <strong>{item.table} </strong>}
                      {item.header && <code className={styles.deepExperimentHeader}>{item.header}</code>}
                      {item.row ? <code>{item.row}</code> : item.excerpt}
                    </td>
                    <td>
                      <PdfPathLink path={item.pdf_path} projectId={projectId} title={item.title}>PDF 第 {item.page} 页</PdfPathLink>
                      <small>{item.status === "source_verified" ? "同行原文" : "同段原文"}</small>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

export function DeepResearchView({
  projectId, projectName, runId, capabilities, versions, selected, draft, setDraft, openRun, onRecordDeleted, openLibrary, openMethodTree, onHypothesize,
}: {
  projectId: string;
  projectName: string;
  runId: string;
  capabilities?: Capabilities;
  versions: PaperVersion[];
  selected: string[];
  draft: DeepResearchDraft;
  setDraft: (value: DeepResearchDraft) => void;
  openRun: (id: string) => void;
  onRecordDeleted: (projectId: string, id: string) => void;
  openLibrary: () => void;
  openMethodTree: () => void;
  onHypothesize?: (sourceRunId: string) => void;
}) {
  const project = projectPath(projectId);
  const tasksPath = project + "/deep-research";
  const cardsPath = project + "/paper-cards";
  const [showArchived, setShowArchived] = useState(false);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [deleteTarget, setDeleteTarget] = useState<TaskSummary>();
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [historyNotice, setHistoryNotice] = useState("");
  const deleteDialog = useRef<HTMLDialogElement>(null);
  const cancelDelete = useRef<HTMLButtonElement>(null);
  const refreshHistory = useRef<HTMLButtonElement>(null);
  const historyUrl = showArchived || historyOffset
    ? tasksPath + "?" + new URLSearchParams({ include_archived: String(showArchived), offset: String(historyOffset) })
    : tasksPath;
  const history = useResource<TaskSummary>(historyUrl);
  const setHistory = history.setItems;
  const [task, setTask] = useState<Task>();
  const [taskError, setTaskError] = useState<{ message: string; reconnecting: boolean }>();
  const [taskAttempt, setTaskAttempt] = useState(0);
  const [actionError, setActionError] = useState("");
  const [acting, setActing] = useState(false);
  const [editTitle, setEditTitle] = useState<{ id: string; value: string }>();
  const { question, selectedOnly } = draft;
  const choice = activeModelChoice(capabilities, draft.modelChoice);
  const profile: ModelProfile = choice === "none" ? "offline" : choice === "model" ? "local" : choice;
  const defaultModel = activeModelChoice(capabilities, undefined);
  const reanalysisProfile = profile === "offline" && defaultModel !== "none" && defaultModel !== "model"
    ? defaultModel : profile;
  const [sending, setSending] = useState(false);
  const [launchError, setLaunchError] = useState("");
  const retryKey = useRef<{ payload: string; key: string } | undefined>(undefined);

  const [cardQuery, setCardQuery] = useState("");
  const [search, setSearch] = useState({ query: "", offset: 0, attempt: 0 });
  const [cards, setCards] = useState<{ items: PaperCard[]; total: number }>();
  const [cardError, setCardError] = useState("");
  const [cardId, setCardId] = useState("");
  const cardTrigger = useRef<HTMLElement>(null);
  const [expandedPapersRun, setExpandedPapersRun] = useState("");

  const shown = task?.id === runId ? task : undefined;
  const doneCount = shown?.progress.completed ?? 0;
  const selectedVersions = versions.filter((version) => selected.includes(version.id));
  const allCount = new Set(versions.map((version) => version.paper_id)).size;
  const validScope = selectedOnly
    ? selectedVersions.length > 0 && new Set(selectedVersions.map((version) => version.paper_id)).size === selectedVersions.length
    : allCount > 0;

  useEffect(() => {
    const dialog = deleteDialog.current;
    if (deleteTarget && dialog && !dialog.open) {
      dialog.showModal();
      cancelDelete.current?.focus();
    }
  }, [deleteTarget]);

  useEffect(() => {
    setTaskError(undefined);
    if (!runId) return;
    return pollResearchTask<Task>(tasksPath + "/" + encodeURIComponent(runId), (entry) => {
      setTask(entry);
      setTaskError(undefined);
      setHistory((previous) => previous.map((item) => item.id === entry.id ? entry : item));
      return isActive(entry.status) || entry.status === "pausing";
    }, (message, reconnecting) => setTaskError({ message, reconnecting }));
  }, [runId, setHistory, taskAttempt, tasksPath]);

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ q: search.query, offset: String(search.offset), limit: String(pageSize) });
    setCardError("");
    request<{ items: PaperCard[]; total: number }>(cardsPath + "?" + params, { signal: controller.signal })
      .then((page) => {
        if (!controller.signal.aborted) setCards(page);
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setCardError(errorMessage(failure));
      });
    return () => controller.abort();
  }, [cardsPath, doneCount, search]);

  async function launch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!question.trim() || !validScope || sending || !capabilities) return;
    setSending(true);
    setLaunchError("");
    const body = {
      question: question.trim(), model_profile: profile,
      ...(selectedOnly ? { version_ids: selectedVersions.map((version) => version.id) } : {}),
    };
    const payload = JSON.stringify(body);
    if (retryKey.current?.payload !== payload) {
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
      retryKey.current = { payload, key };
    }
    try {
      const run = await request<Task>(tasksPath, jsonOptions("POST", body, { "Idempotency-Key": retryKey.current.key }));
      if (run.progress) setTask(run);
      setHistoryOffset(0);
      history.retry();
      setActionError("");
      openRun(run.id);
      retryKey.current = undefined;
    } catch (failure) {
      setLaunchError(errorMessage(failure));
    } finally {
      setSending(false);
    }
  }

  async function control(action: TaskAction) {
    if (acting || !runId) return;
    setActing(true);
    setActionError("");
    try {
      const updated = await request<Task>(tasksPath + "/" + encodeURIComponent(runId) + "/" + action, jsonOptions("POST", {}));
      setTask((previous) => previous?.id === updated.id ? updated : previous);
      setTaskAttempt((attempt) => attempt + 1);
    } catch (failure) {
      setActionError(errorMessage(failure));
    } finally {
      setActing(false);
    }
  }

  async function updateRecord(action: "rename" | "archive" | "restore") {
    if (acting || !shown) return;
    setActing(true);
    setActionError("");
    const path = tasksPath + "/" + encodeURIComponent(shown.id);
    try {
      const updated = await request<Task>(
        action === "restore" ? path + "/restore" : path,
        action === "rename" ? jsonOptions("PATCH", { title: editTitle?.value.trim() }) :
          { method: action === "archive" ? "DELETE" : "POST" },
      );
      setTask((previous) => previous?.id === updated.id ? updated : previous);
      setEditTitle(undefined);
      history.retry();
      setTaskAttempt((attempt) => attempt + 1);
    } catch (failure) {
      setActionError(errorMessage(failure));
    } finally {
      setActing(false);
    }
  }

  async function deleteRecord() {
    if (!deleteTarget || deleting) return;
    const { id } = deleteTarget;
    setDeleting(true);
    setDeleteError("");
    try {
      await request<void>(tasksPath + "/" + encodeURIComponent(id) + "/history", { method: "DELETE" });
      setHistory((entries) => entries.filter((entry) => entry.id !== id));
      if (historyOffset > 0 && history.items.length === 1) {
        setHistoryOffset(Math.max(0, historyOffset - 30));
      }
      history.retry();
      setTask((previous) => previous?.id === id ? undefined : previous);
      onRecordDeleted(projectId, id);
      deleteDialog.current?.close();
      setHistoryNotice("任务记录已删除。");
      refreshHistory.current?.focus();
    } catch (failure) {
      setDeleteError(errorMessage(failure));
    } finally {
      setDeleting(false);
    }
  }

  async function analyzeAgain(versionId?: string, title?: string) {
    if (acting || reanalysisProfile === "offline" || (!versionId && !shown)) return;
    setActing(true);
    setActionError("");
    setCardError("");
    const path = versionId ? tasksPath : tasksPath + "/" + encodeURIComponent(shown!.id) + "/reanalyze";
    const body = versionId ? {
      question: `研读《${title ?? "这篇论文"}》，解释研究动机、核心方法、主要贡献、关键实验和复现边界。`.slice(0, 1600),
      version_ids: [versionId], model_profile: reanalysisProfile, refresh_cards: true,
    } : { model_profile: reanalysisProfile };
    try {
      const run = await request<Task>(path, jsonOptions("POST", body));
      setTask(run);
      setHistoryOffset(0);
      history.retry();
      openRun(run.id);
      setCardId("");
    } catch (failure) {
      if (versionId) setCardError(errorMessage(failure));
      else setActionError(errorMessage(failure));
    } finally {
      setActing(false);
    }
  }

  function openCard(id: string) {
    if (document.activeElement instanceof HTMLElement) cardTrigger.current = document.activeElement;
    setCardId(id);
    requestAnimationFrame(() => {
      const node = document.getElementById("deep-card");
      node?.focus({ preventScroll: true });
      node?.scrollIntoView?.({ block: "start" });
    });
  }

  function closeCard() {
    setCardId("");
    cardTrigger.current?.focus();
  }

  function changeSearch(query: string, offset = 0) {
    setSearch((previous) => ({ query, offset, attempt: previous.attempt + 1 }));
    setCards(undefined);
  }

  return (
    <div className={styles.workspaceView}>
      <header className={styles.viewTitle}>
        <div><span className={styles.viewEyebrow}>{projectName}</span><h1>深度研究</h1></div>
        <div className={styles.deepJumpLinks}>
          {runId && <a href="#deep-task-progress">当前任务</a>}
          {shown?.result && <a href="#deep-report">研究报告</a>}
          <a href="#deep-card-library">论文卡库</a>
          <button type="button" className={styles.textButton} onClick={openMethodTree}>方法图谱</button>
        </div>
      </header>
      <div className={researchStyles.layout}>
        <div className={researchStyles.rail}>
          <section className={`${styles.panel} ${researchStyles.composer}`} aria-labelledby="deep-submit-title">
            <h2 id="deep-submit-title">启动研究</h2>
            <form className={styles.stack} onSubmit={launch}>
              <label>研究指令
                <textarea value={question} onChange={(event) => setDraft({ ...draft, question: event.currentTarget.value })}
                  maxLength={1600} rows={4} required disabled={sending}
                  placeholder="例如按机制分类这些论文，梳理实验条件与结论，并为每篇生成论文卡。" />
              </label>
              <label>论文范围
                <select value={selectedOnly ? "selected" : "all"} disabled={sending}
                  onChange={(event) => setDraft({ ...draft, selectedOnly: event.currentTarget.value === "selected" })}>
                  <option value="all">项目全部论文（{allCount} 篇，各取最新版本）</option>
                  <option value="selected">仅用已选版本（{selectedVersions.length}）</option>
                </select>
              </label>
              {selectedOnly && <div className={styles.actions}>
                <button type="button" className={styles.textButton} onClick={openLibrary}>管理已选版本</button>
                {!validScope && <span className={styles.help}>请为每篇论文选择一个版本。</span>}
              </div>}
              <ModelSelect label="分析模型" offlineLabel="离线取证" choice={choice}
                onChange={(modelChoice) => setDraft({ ...draft, modelChoice })} disabled={sending || !capabilities} capabilities={capabilities} />
              <button type="submit" className={styles.primary} disabled={sending || !validScope || !question.trim() || !capabilities}>
                {sending ? "正在提交…" : "开始深度研究"}
              </button>
            </form>
            {launchError && <p className={styles.error} role="alert">{launchError}</p>}
          </section>
          <section className={`${styles.panel} ${researchStyles.history}`} aria-labelledby="deep-history-title">
            <div className={styles.sectionTop}>
              <h2 id="deep-history-title">任务记录</h2>
              <button ref={refreshHistory} type="button" className={styles.textButton} onClick={history.retry}>刷新列表</button>
            </div>
            <label className={styles.inlineLabel}>
              <input type="checkbox" checked={showArchived} onChange={(event) => {
                setShowArchived(event.currentTarget.checked);
                setHistoryOffset(0);
              }} /> 显示已归档记录
            </label>
            {history.error && <p className={styles.error} role="alert">{history.error}</p>}
            {historyNotice && <p className={styles.help} role="status">{historyNotice}</p>}
            {history.loading && history.items.length === 0 && <p className={styles.help} role="status">正在加载任务记录…</p>}
            {!history.loading && !history.error && history.items.length === 0 && <p className={styles.help}>暂无深度研究任务。</p>}
            <ul className={styles.history}>
              {history.items.map((entry) => (
                <li key={entry.id} className={styles.deepHistoryRow}>
                  <button type="button" aria-pressed={runId === entry.id}
                    onClick={() => { setActionError(""); openRun(entry.id); }}>
                    <span>{entry.title ?? entry.question}</span>
                    <span className={styles.pill} data-status={entry.status}>{entry.archived_at ? "已归档" : statusNames[entry.status]}</span>
                  </button>
                  {isTerminal(entry.status) && (
                    <button type="button" className={styles.deepHistoryDelete} title="删除记录"
                      aria-label={"删除记录 " + (entry.title ?? entry.question)} aria-haspopup="dialog"
                      onClick={() => {
                        setDeleteError("");
                        setHistoryNotice("");
                        setDeleteTarget(entry);
                      }}>
                      <Trash2 size={16} aria-hidden="true" />
                    </button>
                  )}
                </li>
              ))}
            </ul>
            {(historyOffset > 0 || history.items.length === 30) && <div className={styles.actions}>
              <button type="button" disabled={history.loading || historyOffset === 0}
                onClick={() => setHistoryOffset((offset) => Math.max(0, offset - 30))}>上一页</button>
              <button type="button" disabled={history.loading || history.items.length < 30}
                onClick={() => setHistoryOffset((offset) => offset + 30)}>下一页</button>
            </div>}
            <dialog ref={deleteDialog} className={styles.dialog} aria-labelledby="deep-delete-title"
              aria-describedby="deep-delete-description"
              onCancel={(event) => { if (deleting) event.preventDefault(); }}
              onClose={() => setDeleteTarget(undefined)}>
              <h3 id="deep-delete-title">删除深度研究记录</h3>
              <p id="deep-delete-description" className={styles.deepDeleteDescription}>
                将永久删除「{deleteTarget?.title ?? deleteTarget?.question}」的任务记录、报告和处理进度。
                已生成的论文卡仍可在论文卡库中查阅。
              </p>
              {deleteError && <p className={styles.error} role="alert">{deleteError}</p>}
              <div className={styles.actions}>
                <button ref={cancelDelete} type="button" disabled={deleting} onClick={() => deleteDialog.current?.close()}>取消删除</button>
                <button type="button" disabled={deleting} className={styles.deepConfirmDelete} onClick={() => void deleteRecord()}>
                  {deleting ? "正在删除…" : "确认删除"}
                </button>
              </div>
            </dialog>
          </section>
        </div>
        <div className={`${styles.deepMain} ${researchStyles.main}`}>
          {runId && (
            <section id="deep-task-progress" className={`${styles.panel} ${researchStyles.task}`} aria-labelledby="deep-progress-title">
              <div className={styles.sectionTop}>
                <h2 id="deep-progress-title">{shown?.title ?? shown?.question ?? "研究进度"}</h2>
                {shown && <span className={styles.pill} role="status" data-status={shown.status}>{statusNames[shown.status]}</span>}
              </div>
              {!shown && !taskError && <p className={styles.help} role="status">正在加载任务…</p>}
              {taskError && <div className={styles.actions}>
                <p className={styles.error} role="alert">{taskError.message}
                  {taskError.reconnecting && " 正在自动重试。"}</p>
                <button type="button" onClick={() => setTaskAttempt((attempt) => attempt + 1)}>重试进度查询</button>
              </div>}
              {shown && (
                <>
                  {shown.title && shown.title !== shown.question && <p className={styles.help}>{shown.question}</p>}
                  {editTitle?.id === shown.id ? (
                    <form className={styles.stack} onSubmit={(event) => {
                      event.preventDefault();
                      void updateRecord("rename");
                    }}>
                      <label>任务标题
                        <input value={editTitle.value} maxLength={240} required
                          onChange={(event) => setEditTitle({ id: shown.id, value: event.currentTarget.value })} />
                      </label>
                      <div className={styles.actions}>
                        <button type="submit" disabled={acting || !editTitle.value.trim()}>保存标题</button>
                        <button type="button" onClick={() => setEditTitle(undefined)}>取消编辑</button>
                      </div>
                    </form>
                  ) : (
                    <div className={styles.actions}>
                      <button type="button" disabled={acting}
                        onClick={() => setEditTitle({ id: shown.id, value: (shown.title ?? shown.question).slice(0, 240) })}>重命名</button>
                      {isTerminal(shown.status) && (shown.archived_at
                        ? <button type="button" disabled={acting} onClick={() => void updateRecord("restore")}>恢复记录</button>
                        : <button type="button" disabled={acting} onClick={() => void updateRecord("archive")}>归档记录</button>)}
                      {isTerminal(shown.status) && reanalysisProfile !== "offline" &&
                        <button type="button" disabled={acting} onClick={() => void analyzeAgain()}>
                          {reanalysisProfile === "local" ? "用本地模型重新分析" : "用远程 API 重新分析"}
                        </button>}
                    </div>
                  )}
                  <progress className={styles.deepProgress} aria-label="逐篇取证进度" max={Math.max(1, shown.progress.total)}
                    value={Math.min(shown.progress.total, doneCount + shown.progress.failed)} />
                  <div className={styles.runFacts}>
                    <span>{shown.model_profile === "offline" ? "离线取证" : shown.model_label
                      ? modelDisplay(shown.model_label, shown.model_profile)
                      : shown.model_profile === "local" ? "本地模型" : "远程 API"}</span>
                    <span>已完成 {doneCount} / {shown.progress.total} 篇</span>
                    <span>复用 {shown.progress.reused} 篇</span>
                    <span>失败 {shown.progress.failed} 篇</span>
                    <span>取证覆盖 {shown.progress.scanned_pages}{shown.progress.total_pages ? " / " + shown.progress.total_pages : ""} 页</span>
                    <span>卡片模型处理 {shown.progress.model_pages} 页</span>
                    {typeof shown.model_calls === "number" && <span>本次调用模型 {shown.model_calls} 次</span>}
                  </div>
                  {!!shown.saved_sections?.length &&
                    <p className={styles.help}>已保存报告章节 · {shown.saved_sections.join("、")}</p>}
                  {shown.error && <p className={styles.error} role="alert">{shown.error}</p>}
                  {shown.status === "pausing" && <p className={styles.help}>正在保存当前论文的处理结果，完成后暂停。</p>}
                  <div className={styles.actions}>
                    {isActive(shown.status) && <button type="button" disabled={acting} onClick={() => void control("pause")}>暂停</button>}
                    {shown.status === "paused" && <button type="button" disabled={acting} onClick={() => void control("resume")}>继续</button>}
                    {shown.status === "pausing" && <button type="button" disabled={acting} onClick={() => void control("resume")}>撤销暂停</button>}
                    {(isActive(shown.status) || shown.status === "pausing" || shown.status === "paused") &&
                      <button type="button" disabled={acting} onClick={() => void control("cancel")}>取消任务</button>}
                  </div>
                  {actionError && <p className={styles.error} role="alert">{actionError}</p>}
                  <details key={runId} onToggle={(event) => setExpandedPapersRun(event.currentTarget.open ? runId : "")}>
                    <summary>逐篇处理记录</summary>
                    {expandedPapersRun === runId && <DeepResearchPapers key={runId}
                      path={tasksPath + "/" + encodeURIComponent(runId) + "/papers"} total={shown.progress.total}
                      processed={doneCount + shown.progress.failed} openCard={openCard} />}
                  </details>
                </>
              )}
            </section>
          )}
          {shown?.result && <>
            <DeepResult result={shown.result} openCard={openCard} projectId={projectId}
              exportUrl={apiBase() + tasksPath + "/" + encodeURIComponent(runId) + "/export/md"} />
            {onHypothesize && (shown.status === "completed" || shown.status === "partial") &&
              <div className={styles.actions}>
                <button type="button" className={styles.primary} onClick={() => onHypothesize(runId)}>从此报告生成研究假设</button>
              </div>}
          </>}
          <section id="deep-card-library" className={styles.panel} aria-labelledby="deep-library-title">
            <div className={styles.sectionTop}>
              <h2 id="deep-library-title">论文卡库</h2>
              {cards && <span className={styles.help}>{cards.total} 张卡片</span>}
            </div>
            <form className={styles.deepSearch} onSubmit={(event) => { event.preventDefault(); changeSearch(cardQuery.trim()); }}>
              <label><span className={styles.screenReader}>检索论文卡</span>
                <input type="search" value={cardQuery} onChange={(event) => setCardQuery(event.currentTarget.value)}
                  aria-label="检索论文卡" placeholder="论文、方法、数据集或硬件" maxLength={200} />
              </label>
              <button type="submit">检索</button>
            </form>
            {cardError && <div className={styles.actions}>
              <p className={styles.error} role="alert">{cardError}</p>
              <button type="button" onClick={() => changeSearch(search.query, search.offset)}>重试检索</button>
            </div>}
            {!cards && !cardError && <p className={styles.help} role="status">正在加载论文卡…</p>}
            {cards && !cards.items.length && !cardError && <p className={styles.help}>
              {search.query ? "没有找到匹配的论文卡。" : "深度研究生成的论文卡会显示在这里。"}
            </p>}
            {!!cards?.items.length && (
              <ul className={styles.deepCardList}>
                {cards.items.map((card) => (
                  <li key={card.id}>
                    <button type="button" className={styles.textButton} aria-expanded={cardId === card.id}
                      onClick={() => openCard(card.id)}>{card.title}</button>
                    <small>{cardStatus(card.status)} · {card.fields.length} 项</small>
                  </li>
                ))}
              </ul>
            )}
            {cards && (search.offset > 0 || search.offset + pageSize < cards.total) && <div className={styles.actions}>
              <button type="button" disabled={search.offset === 0}
                onClick={() => changeSearch(search.query, Math.max(0, search.offset - pageSize))}>上一页</button>
              <button type="button" disabled={search.offset + pageSize >= cards.total}
                onClick={() => changeSearch(search.query, search.offset + pageSize)}>下一页</button>
            </div>}
            {cardId && <PaperCardView key={cardId} base={cardsPath} projectId={projectId} cardId={cardId} close={closeCard}
              reanalyze={reanalysisProfile === "offline" ? undefined : (versionId, title) => void analyzeAgain(versionId, title)}
              reanalyzing={acting} />}
          </section>
        </div>
      </div>
    </div>
  );
}
