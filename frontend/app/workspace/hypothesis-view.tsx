import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { errorMessage, jsonOptions, projectPath, request } from "./api";
import type { Capabilities, ModelProfileId } from "./api";
import { HypothesisTimeline, hypothesisStageLabel } from "./hypothesis-timeline";
import type { HypothesisStage } from "./hypothesis-timeline";
import { pollResearchTask } from "./research-polling";
import researchStyles from "./research.module.css";
import { PdfLink } from "./pdf-link";
import styles from "./workspace.module.css";

export type HypothesisScope = { sourceRunId?: string; methodNodeId?: string };
type Mode = "quick" | "standard" | "deep";
type Status = "queued" | "running" | "pausing" | "paused" | "completed" | "partial" | "cancelled" | "failed";
type Verdict = "ready_to_test" | "covered" | "refuted" | "unresolved" | "draft";
type Action = "pause" | "resume" | "cancel" | "delete";
type HypothesisModel = Extract<ModelProfileId, "api_sol" | "api_astra">;
type Followup = { runId: string; cardId: string; title: string };
type LocalEvidence = { source_kind?: "local"; id: string; version_id: string; title: string; page: number; quote: string };
type PublicLane = "recent" | "cross_domain" | "followup";
type PublicEvidence = {
  source_kind: "public"; id: string; title: string; quote: string; source_url: string;
  evidence_level: "abstract" | "full_text"; locator?: string; page?: number | null;
  published?: string; paper_id?: string;
};
type Evidence = LocalEvidence | PublicEvidence;
type PublicResearch = {
  topic: string;
  searches: Array<{ lane: PublicLane; query: string; status: "completed" | "empty" | "unavailable"; paper_count: number }>;
  papers: PublicEvidence[];
};
type Card = {
  id: string; title: string; hypothesis: string; gap: string; mechanism: string;
  predictions: string[]; prior_work: string; experiment: string; falsifier: string; status: Verdict;
  objections: Array<{ id: string; claim: string; resolution: string; evidence_ids: string[] }>;
  rounds: Array<{ number: number; status: Verdict; summary: string; query: string; evidence_ids: string[]; revision: string }>;
  evidence: Evidence[];
  transfer?: {
    source_mechanism: string; target_assumption: string; failure_boundary: string; prediction: string; evidence_ids: string[];
  };
  stop_reason: string;
};
type Result = {
  brief: string;
  cards: Card[];
  stop_reason: string;
  primary_card_id?: string | null;
  coverage: { papers: number; evidence_papers: number; reviewed: number; proposed: number };
  public_research?: PublicResearch | null;
};
type Run = {
  id: string; question: string; mode: Mode; status: Status; error?: string | null;
  model_label?: string; model_calls?: number; public_topic?: string | null;
  progress?: { total: number; phases: unknown; latest_phase?: string | null; timeline?: HypothesisStage[] };
  result?: Result | null;
};

const modes: Record<Mode, string> = { quick: "快速 · 最多 1 轮", standard: "标准 · 每个候选最多 2 轮", deep: "深度 · 重点候选最多 3 轮" };
const models: ReadonlyArray<{ id: HypothesisModel; name: string }> = [
  { id: "api_sol", name: "GPT-6.2 Sol" },
  { id: "api_astra", name: "GPT-6.2 Astra" },
];
const statuses: Record<Status, string> = {
  queued: "排队中", running: "执行中", pausing: "正在暂停", paused: "已暂停",
  completed: "已完成", partial: "部分完成", cancelled: "已取消", failed: "失败",
};
const verdicts: Record<Verdict, string> = {
  ready_to_test: "待实验", covered: "已有工作覆盖", refuted: "已反驳", unresolved: "尚有争议", draft: "待审草稿",
};
const publicLanes: Record<PublicLane, string> = { recent: "近期相关", cross_domain: "跨领域", followup: "定向补查" };
const publicSearchStatuses: Record<PublicResearch["searches"][number]["status"], string> = {
  completed: "已检索", empty: "没有命中", unavailable: "来源暂不可用",
};
const stopReasons: Record<string, string> = {
  ready_to_test: "已形成可区分竞争解释的实验。", covered: "已有工作覆盖核心主张。",
  refuted: "已找到反驳核心主张的依据。", unresolved: "仍有需要核查的争议。",
  no_material_objection: "本轮没有发现可改变判定的异议。",
  model_budget: "已达到模型调用上限。", round_limit: "已达到辩论轮数上限。",
  evidence_exhausted: "已用完可执行的补查路径。", completed: "已完成审阅。",
};

function pollable(status: Status) {
  return status === "queued" || status === "running" || status === "pausing";
}

function publicEvidenceLocation(source: PublicEvidence) {
  if (source.evidence_level === "abstract") return "论文摘要";
  return source.page ? `公开 PDF 第 ${source.page} 页` : source.locator || "公开全文";
}

function EvidenceLink({ projectId, source, brief }: { projectId: string; source: Evidence; brief?: boolean }) {
  let href: string | undefined;
  let label: string;
  if (source.source_kind === "public") {
    try {
      const url = new URL(source.source_url);
      if (url.protocol === "https:" && !url.username && !url.password) href = url.href;
    } catch { /* Keep evidence visible if its source URL is unavailable. */ }
    label = `${source.title} · ${publicEvidenceLocation(source)}`;
  } else {
    label = brief ? `PDF 第 ${source.page} 页` : `${source.title} · 第 ${source.page} 页`;
    return <PdfLink projectId={projectId} versionId={source.version_id} title={source.title} page={source.page}>{label}</PdfLink>;
  }
  return href ? <a href={href} target="_blank" rel="noreferrer" title={source.title}>{label}</a> : <span>{label}</span>;
}

function PublicResearchPanel({ value, projectId }: { value: PublicResearch; projectId: string }) {
  const paperCount = new Set(value.papers.map((source) => source.paper_id ?? source.source_url)).size;
  return <section className={`${styles.panel} ${styles.stack}`} aria-labelledby="hypothesis-public-title">
    <h2 id="hypothesis-public-title">公开文献检索</h2>
    <div className={styles.runFacts}>
      <span>公开检索关键词 · {value.topic}</span>
      <span>来源 {paperCount} 篇</span>
    </div>
    {value.searches.length > 0 && <details className={styles.deepTopic}>
      <summary>检索记录（{value.searches.length} 次）</summary>
      <ol className={styles.deepFieldSources}>{value.searches.map((entry, index) => (
        <li key={index}>
          <strong>{publicLanes[entry.lane]}</strong>
          <p>{entry.query}</p>
          <p className={styles.help}>{publicSearchStatuses[entry.status]}{entry.status === "completed" ? ` · ${entry.paper_count} 篇` : ""}</p>
        </li>
      ))}</ol>
    </details>}
    {value.papers.length > 0 && <details className={styles.deepTopic}>
      <summary>公开证据（{value.papers.length} 条）</summary>
      <ul className={styles.deepFieldSources}>{value.papers.map((source) => (
        <li key={source.id}>
          <EvidenceLink projectId={projectId} source={source} />
          {source.published && <p className={styles.help}>{source.published.slice(0, 10)}</p>}
        </li>
      ))}</ul>
    </details>}
  </section>;
}

function HypothesisResult({ value, projectId, followCard, disabled }: {
  value: Result; projectId: string; followCard: (card: Card) => void; disabled: boolean;
}) {
  const { coverage } = value;
  const evidenceById = new Map(value.cards.flatMap((card) => card.evidence.map((source) => [source.id, source] as const)));
  const primary = value.cards.find((card) => card.id === value.primary_card_id);
  return <div className={styles.deepOutputs}>
    <section id="hypothesis-brief" className={`${styles.panel} ${researchStyles.report}`} aria-labelledby="hypothesis-brief-title">
      <h2 id="hypothesis-brief-title">研究简报</h2>
      <div className={styles.runFacts}>
        <span>范围 {coverage.papers} 篇</span>
        <span>有据可查 {coverage.evidence_papers} 篇</span>
        <span>候选 {coverage.proposed} 条</span>
        <span>已审阅 {coverage.reviewed} 条</span>
      </div>
      {value.brief && <div className={styles.deepCardField}><p>{value.brief.split(/(?<!\w)([EP][a-f0-9]{10})(?!\w)/).map((part, index) => {
        const source = evidenceById.get(part);
        return source ? <EvidenceLink key={index} projectId={projectId} source={source} brief /> : part;
      })}</p></div>}
      {primary && <p><strong>优先验证 </strong><a href={`#hypothesis-card-${primary.id}`}>{primary.title}</a></p>}
      {value.stop_reason && <p className={styles.help}>{stopReasons[value.stop_reason] ?? value.stop_reason}</p>}
      {value.cards.length === 0 && <p className={styles.help}>这次研究没有产出候选假设卡。</p>}
    </section>
    {value.public_research && <PublicResearchPanel value={value.public_research} projectId={projectId} />}
    {value.cards.map((card) => <HypothesisCard key={card.id} card={card} projectId={projectId}
      followCard={() => followCard(card)} disabled={disabled} />)}
  </div>;
}

function HypothesisCard({ card, projectId, followCard, disabled }: {
  card: Card; projectId: string; followCard: () => void; disabled: boolean;
}) {
  const evidenceById = new Map(card.evidence.map((evidence) => [evidence.id, evidence]));
  function references(ids: string[]) {
    const sources = ids.flatMap((id) => evidenceById.get(id) ?? []);
    return sources.length > 0 && <ul className={styles.deepFieldSources}>{sources.map((source) => (
      <li key={source.id}><EvidenceLink projectId={projectId} source={source} /></li>
    ))}</ul>;
  }
  const fields = [
    ["研究缺口", card.gap], ["机制", card.mechanism], ["最近工作", card.prior_work],
    ["最小区分实验", card.experiment], ["证伪条件", card.falsifier],
  ];
  const transfer = card.transfer;
  return <article className={`${styles.panel} ${styles.deepCard} ${researchStyles.hypothesisCard}`}
    aria-label={card.title} id={`hypothesis-card-${card.id}`}>
    <div className={styles.sectionTop}>
      <h2>{card.title}</h2>
      <span className={styles.pill} data-status={card.status === "ready_to_test" ? "completed" : "awaiting_review"}>
        {verdicts[card.status]}
      </span>
    </div>
    <div className={styles.deepCardField}><p>{card.hypothesis}</p></div>
    {fields.filter(([, value]) => value).map(([label, value]) => (
      <section className={styles.deepCardField} key={label}><h3>{label}</h3><p>{value}</p></section>
    ))}
    {transfer && <section className={styles.deepCardField}>
      <h3>跨领域机制迁移</h3>
      <ul className={styles.deepMembers}>
        <li><strong>原领域机制 </strong>{transfer.source_mechanism}</li>
        <li><strong>迁移前提 </strong>{transfer.target_assumption}</li>
        <li><strong>失效边界 </strong>{transfer.failure_boundary}</li>
        <li><strong>可检验预测 </strong>{transfer.prediction}</li>
      </ul>
      {references(transfer.evidence_ids)}
    </section>}
    {card.predictions.length > 0 && <section className={styles.deepCardField}>
      <h3>可检验预测</h3>
      <ul className={styles.deepMembers}>{card.predictions.map((prediction, index) => <li key={index}>{prediction}</li>)}</ul>
    </section>}
    {card.objections.length > 0 && <details className={styles.deepTopic}>
      <summary>关键异议（{card.objections.length}）</summary>
      <ol className={styles.deepFieldSources}>{card.objections.map((objection) => <li key={objection.id}>
        <strong>{objection.claim}</strong>
        <p>{objection.resolution}</p>
        {references(objection.evidence_ids)}
      </li>)}</ol>
    </details>}
    {card.rounds.length > 0 && <details className={styles.deepTopic}>
      <summary>辩论与修订（{card.rounds.length} 轮）</summary>
      <ol className={styles.deepFieldSources}>{card.rounds.map((round) => <li key={round.number}>
        <strong>第 {round.number} 轮 · {verdicts[round.status]}</strong>
        <p>{round.summary}</p>
        {round.revision && <p><strong>修订 </strong>{round.revision}</p>}
        {round.query && <p className={styles.help}>补查检索词 · {round.query}</p>}
        {references(round.evidence_ids)}
      </li>)}</ol>
    </details>}
    {card.evidence.length > 0 && <details className={styles.deepTopic}>
      <summary>{card.evidence.some((source) => source.source_kind === "public") ? "引用证据" : "原页证据"}（{card.evidence.length}）</summary>
      <ul className={styles.deepFieldSources}>{card.evidence.map((source) => <li key={source.id}>
        <blockquote className={styles.quote}>{source.quote}</blockquote>
        <EvidenceLink projectId={projectId} source={source} />
      </li>)}</ul>
    </details>}
    {card.stop_reason && <p className={styles.help}>{stopReasons[card.stop_reason] ?? card.stop_reason}</p>}
    <div className={styles.actions}>
      <button type="button" onClick={followCard} disabled={disabled}>沿此假设继续</button>
    </div>
  </article>;
}

export function HypothesisView({
  projectId, projectName, runId, scope, paperCount, capabilities, openRun, resetScope,
}: {
  projectId: string; projectName: string; runId?: string; scope: HypothesisScope; paperCount: number;
  capabilities?: Capabilities; openRun: (id: string) => void; resetScope: () => void;
}) {
  const path = projectPath(projectId) + "/hypothesis-runs";
  const runPath = path + "/" + encodeURIComponent(runId ?? "");
  const [question, setQuestion] = useState("");
  const [searchPublicPapers, setSearchPublicPapers] = useState(false);
  const [publicTopic, setPublicTopic] = useState("");
  const [mode, setMode] = useState<Mode>("standard");
  const [preferredModel, setPreferredModel] = useState<HypothesisModel>("api_sol");
  const [followup, setFollowup] = useState<Followup>();
  const [runs, setRuns] = useState<Run[]>();
  const [task, setTask] = useState<Run>();
  const [listError, setListError] = useState("");
  const [taskError, setTaskError] = useState<{ message: string; reconnecting: boolean }>();
  const [launchError, setLaunchError] = useState("");
  const [actionError, setActionError] = useState("");
  const [listAttempt, setListAttempt] = useState(0);
  const [taskAttempt, setTaskAttempt] = useState(0);
  const [starting, setStarting] = useState(false);
  const [acting, setActing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState("");
  const idempotency = useRef<{ body: string; key: string } | undefined>(undefined);
  const questionInput = useRef<HTMLTextAreaElement>(null);
  const configured = new Set(capabilities?.models?.map((profile) => profile.id));
  const choice = configured.has(preferredModel) ? preferredModel : models.find(({ id }) => configured.has(id))?.id ?? "";
  const validScope = Boolean(followup || scope.sourceRunId || scope.methodNodeId || paperCount);
  const canLaunch = Boolean(question.trim() && validScope && choice && (!searchPublicPapers || publicTopic.trim()));
  const current = task?.id === runId ? task : undefined;
  const latestPhase = current?.progress?.latest_phase;
  const timeline = current?.progress?.timeline ?? [];

  useEffect(() => {
    const controller = new AbortController();
    setListError("");
    request<{ runs: Run[] }>(path, { signal: controller.signal }).then((response) => {
      if (!controller.signal.aborted) setRuns(response.runs);
    }).catch((failure) => {
      if (!controller.signal.aborted) setListError(errorMessage(failure));
    });
    return () => controller.abort();
  }, [listAttempt, path]);

  useEffect(() => {
    setConfirmDelete("");
    setActionError("");
  }, [runId]);

  useEffect(() => {
    setTaskError(undefined);
    if (!runId) return;
    return pollResearchTask<Run>(runPath, (entry) => {
      setTask(entry);
      setTaskError(undefined);
      setRuns((previous) => previous?.map((item) => item.id === entry.id ? entry : item));
      return pollable(entry.status);
    }, (message, reconnecting) => setTaskError({ message, reconnecting }));
  }, [runId, runPath, taskAttempt]);

  async function launch(event: FormEvent) {
    event.preventDefault();
    if (!canLaunch || starting || acting) return;
    setStarting(true);
    setLaunchError("");
    const body = {
      question: question.trim(), mode, model_profile: choice,
      ...(searchPublicPapers ? { public_topic: publicTopic.trim() } : {}),
      ...(followup
        ? { parent_run_id: followup.runId, parent_card_id: followup.cardId }
        : { source_run_id: scope.sourceRunId, method_node_id: scope.methodNodeId }),
    };
    const payload = JSON.stringify(body);
    if (idempotency.current?.body !== payload) {
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
      idempotency.current = { body: payload, key };
    }
    try {
      const entry = await request<Run>(path, jsonOptions("POST", body, { "Idempotency-Key": idempotency.current.key }));
      idempotency.current = undefined;
      setTask(entry);
      setRuns((previous) => [entry, ...(previous ?? []).filter((item) => item.id !== entry.id)]);
      setListAttempt((attempt) => attempt + 1);
      setSearchPublicPapers(false);
      if (followup) {
        setFollowup(undefined);
        setQuestion("");
      }
      openRun(entry.id);
    } catch (failure) {
      setLaunchError(errorMessage(failure));
    } finally {
      setStarting(false);
    }
  }

  async function control(action: Action) {
    if (!current || acting || starting) return;
    setActing(true);
    setActionError("");
    try {
      if (action === "delete") {
        await request<void>(runPath, { method: "DELETE" });
        setRuns((previous) => previous?.filter((entry) => entry.id !== runId));
        setListAttempt((attempt) => attempt + 1);
        setConfirmDelete("");
        openRun("");
      } else {
        const updated = await request<Run>(runPath + "/" + action, jsonOptions("POST", {}));
        setTask(updated);
        setRuns((previous) => previous?.map((entry) => entry.id === updated.id ? updated : entry));
        setTaskAttempt((attempt) => attempt + 1);
      }
    } catch (failure) {
      setActionError(errorMessage(failure));
    } finally {
      setActing(false);
    }
  }

  function followCard(card: Card) {
    if (!current) return;
    setFollowup({ runId: current.id, cardId: card.id, title: card.title });
    setQuestion(`围绕「${card.title}」继续研究。优先查证最接近的工作和未解决的异议，细化最小区分实验与证伪条件。`);
    setLaunchError("");
    questionInput.current?.focus();
  }

  return <div className={styles.workspaceView}>
    <header className={styles.viewTitle}>
      <div><span className={styles.viewEyebrow}>{projectName}</span><h1>研究假设</h1></div>
      {runId && <nav className={styles.deepJumpLinks} aria-label="假设研究导航">
        <a href="#hypothesis-run">当前任务</a>
        {timeline.length > 0 && <a href="#hypothesis-timeline">执行过程</a>}
        {current?.result && <a href="#hypothesis-brief">研究简报</a>}
      </nav>}
    </header>
    <div className={researchStyles.layout}>
      <div className={researchStyles.rail}>
        <section className={`${styles.panel} ${researchStyles.composer}`} aria-labelledby="hypothesis-start-title">
          <h2 id="hypothesis-start-title">生成研究假设</h2>
          <form onSubmit={launch} className={styles.stack}>
            <label>研究问题
              <textarea ref={questionInput} rows={4} maxLength={1600} required value={question} disabled={starting}
                placeholder="例如，梳理视觉 Token 剪枝的未解问题，提出一个可用最小对照验证的假设。"
                onChange={(event) => setQuestion(event.currentTarget.value)} />
            </label>
            <p className={styles.help}>
              {followup ? "论文范围 · 上轮研究锁定的论文版本" : scope.sourceRunId
                ? "论文范围 · 深度研究锁定的论文版本" : scope.methodNodeId
                  ? "论文范围 · 所选方法分支及子类" : "论文范围 · 项目全部论文（" + paperCount + " 篇）"}
            </p>
            {followup && <div className={styles.actions}>
              <p className={styles.help}>沿用假设 · {followup.title}</p>
              <button type="button" disabled={starting} onClick={() => setFollowup(undefined)}>移除上轮假设</button>
            </div>}
            {!followup && (scope.sourceRunId || scope.methodNodeId) &&
              <button type="button" disabled={starting} onClick={resetScope}>改用项目全部论文</button>}
            <label>辩论深度
              <select value={mode} disabled={starting} onChange={(event) => setMode(event.currentTarget.value as Mode)}>
                {Object.entries(modes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <label>分析模型
              <select value={choice} disabled={starting || !capabilities} aria-describedby="hypothesis-model-help"
                onChange={(event) => setPreferredModel(event.currentTarget.value as HypothesisModel)}>
                <option value="" disabled>请选择已配置的模型</option>
                {models.map(({ id, name }) => <option key={id} value={id} disabled={!configured.has(id)}>
                  {name}{configured.has(id) ? "" : "（未配置）"}
                </option>)}
              </select>
            </label>
            <p id="hypothesis-model-help" className={styles.help}>远程模型会处理研究问题和取证所需的论文摘录。</p>
            <label className={styles.inlineLabel}>
              <input type="checkbox" checked={searchPublicPapers} disabled={starting}
                onChange={(event) => setSearchPublicPapers(event.currentTarget.checked)} />
              检索公开文献
            </label>
            {searchPublicPapers && <>
              <label>公开检索关键词
                <input type="text" required value={publicTopic} maxLength={180} placeholder="visual token pruning" disabled={starting}
                  aria-describedby="hypothesis-public-search-help"
                  onChange={(event) => setPublicTopic(event.currentTarget.value)} />
              </label>
              <p id="hypothesis-public-search-help" className={styles.help}>
                输入可公开的英文关键词，查找近期论文与跨领域方法。公开检索从这组关键词扩展。
              </p>
            </>}
            <button type="submit" className={styles.primary} disabled={starting || acting || !canLaunch}>
              {starting ? "正在提交…" : "启动假设研究"}
            </button>
          </form>
          {launchError && <p className={styles.error} role="alert">{launchError}</p>}
        </section>
        <section className={`${styles.panel} ${researchStyles.history}`} aria-labelledby="hypothesis-history-title">
          <div className={styles.sectionTop}>
            <h2 id="hypothesis-history-title">假设研究记录</h2>
            <button type="button" className={styles.textButton} onClick={() => setListAttempt((attempt) => attempt + 1)}>刷新列表</button>
          </div>
          {listError && <p className={styles.error} role="alert">{listError}</p>}
          {!listError && !runs && <p className={styles.help} role="status">正在加载记录…</p>}
          {runs?.length === 0 && <p className={styles.help}>暂无假设研究记录。</p>}
          {!!runs?.length && <ul className={styles.history}>{runs.map((entry) => (
            <li key={entry.id}>
              <button type="button" disabled={starting || acting} aria-pressed={runId === entry.id} onClick={() => openRun(entry.id)}>
                <span>{entry.question}</span><span className={styles.pill} data-status={entry.status}>{statuses[entry.status]}</span>
              </button>
            </li>
          ))}</ul>}
        </section>
      </div>
      {!runId && <section className={`${styles.panel} ${researchStyles.empty}`} aria-labelledby="hypothesis-empty-title">
        <h2 id="hypothesis-empty-title">未打开研究记录</h2>
        <p>填写研究问题开始研讨，或选择一条记录查看研究简报、候选假设和证据。</p>
        <button type="button" onClick={() => questionInput.current?.focus()}>填写研究问题</button>
      </section>}
      {runId && <div className={`${styles.deepMain} ${researchStyles.main}`}>
        <section id="hypothesis-run" className={`${styles.panel} ${researchStyles.task}`} aria-labelledby="hypothesis-run-title">
          <div className={styles.sectionTop}>
            <h2 id="hypothesis-run-title">{current?.question ?? "假设研究进度"}</h2>
            {current && <span role="status" className={styles.pill} data-status={current.status}>{statuses[current.status]}</span>}
          </div>
          {!current && !taskError && <p className={styles.help} role="status">正在加载任务…</p>}
          {taskError && <div className={styles.actions}>
            <p className={styles.error} role="alert">{taskError.message}
              {taskError.reconnecting && " 正在自动重试。"}</p>
            <button type="button" onClick={() => setTaskAttempt((attempt) => attempt + 1)}>重试进度查询</button>
          </div>}
          {current && <>
            <div className={styles.runFacts}>
              <span>{modes[current.mode]}</span>
              {typeof current.progress?.total === "number" && <span>锁定 {current.progress.total} 篇</span>}
              {latestPhase && timeline.length === 0 && <span>最近阶段 · {hypothesisStageLabel(latestPhase)}</span>}
              {current.model_label && <span>{current.model_label}</span>}
              {typeof current.model_calls === "number" && <span>模型调用 {current.model_calls} 次</span>}
              {current.public_topic && <span>已开启公开文献检索</span>}
            </div>
            {current.error && <p className={styles.error} role="alert">{current.error}</p>}
            <div className={styles.actions}>
              {(current.status === "queued" || current.status === "running") &&
                <button type="button" disabled={acting} onClick={() => void control("pause")}>暂停</button>}
              {(current.status === "paused" || current.status === "pausing") &&
                <button type="button" disabled={acting} onClick={() => void control("resume")}>
                  {current.status === "pausing" ? "撤销暂停" : "继续"}
                </button>}
              {(pollable(current.status) || current.status === "paused") ?
                <button type="button" disabled={acting} onClick={() => void control("cancel")}>取消任务</button> :
                <button type="button" disabled={acting} onClick={() => setConfirmDelete(current.id)}>删除记录</button>}
            </div>
            {confirmDelete === current.id && <div className={styles.actions}>
              <p>删除本次简报、假设卡和辩论记录。</p>
              <button type="button" disabled={acting} onClick={() => setConfirmDelete("")}>保留记录</button>
              <button type="button" disabled={acting} className={styles.deepConfirmDelete} onClick={() => void control("delete")}>确认删除</button>
            </div>}
            {actionError && <p className={styles.error} role="alert">{actionError}</p>}
          </>}
        </section>
        {timeline.length > 0 && <HypothesisTimeline key={current?.id} steps={timeline} projectId={projectId} />}
        {current?.result && <HypothesisResult projectId={projectId} value={current.result} followCard={followCard}
          disabled={starting || acting} />}
      </div>}
    </div>
  </div>;
}
