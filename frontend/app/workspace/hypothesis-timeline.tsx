import { useState } from "react";

import { PdfPathLink } from "./pdf-link";
import researchStyles from "./research.module.css";
import styles from "./workspace.module.css";

type StageStatus = "running" | "completed" | "failed" | "interrupted";
type Source = {
  id: string;
  title: string;
  pdf_path?: string;
  source_url?: string;
  page?: number | null;
  source_kind?: "local" | "public";
};

export type HypothesisStage = {
  phase: string;
  status: StageStatus;
  started_at?: number | null;
  finished_at?: number | null;
  summary?: string;
  details?: string[];
  sources?: Source[];
};

const statusLabels: Record<StageStatus, string> = {
  running: "进行中",
  completed: "已完成",
  failed: "失败",
  interrupted: "已中断",
};
const stageLabels: Record<string, string> = {
  corpus: "整理文献证据",
  "proposal:theory": "理论提案",
  "proposal:empirical": "实证提案",
  "public:plan": "规划公开文献检索",
  "public:refine": "规划定向补查",
  "critic:opening-search-plan": "反方拟定检索词",
  brief: "撰写研究简报",
  verify: "核验最终引文",
};
const publicLabels: Record<string, string> = {
  recent: "检索近期论文",
  cross_domain: "检索跨领域论文",
  followup: "定向补查公开文献",
};
const debateLabels: Record<string, string> = {
  critic: "反方质询",
  author: "作者回应与修订",
  "experiment-review": "复核实验设计",
  judge: "裁判审阅",
  decision: "本轮判定",
};

export function hypothesisStageLabel(phase: string) {
  if (Object.hasOwn(stageLabels, phase)) return stageLabels[phase];
  const [group, round, operation] = phase.split(":");
  if (group === "public" && Object.hasOwn(publicLabels, round)) return publicLabels[round];
  if (/^H[1-9]\d*$/.test(group) && /^round-[1-9]\d*$/.test(round ?? "")) {
    const label = operation?.startsWith("lookup-") ? "检索库内证据" :
      Object.hasOwn(debateLabels, operation) ? debateLabels[operation] : "研讨";
    return `${group} · 第 ${round.slice(6)} 轮 · ${label}`;
  }
  return "处理研究任务";
}

function SourceLink({ source, projectId }: { source: Source; projectId: string }) {
  let href: string | undefined;
  const label = source.page ? `${source.title} · 第 ${source.page} 页` : source.title;
  if (source.source_kind === "public" && source.source_url) {
    try {
      const url = new URL(source.source_url);
      if (url.origin === "https://arxiv.org" && !url.username && !url.password &&
          /^\/(abs|pdf)\/[a-z0-9./-]+$/i.test(url.pathname)) href = url.href;
    } catch { /* Display the source title when its link is unavailable. */ }
  } else if (source.source_kind !== "public" && source.pdf_path) {
    return <PdfPathLink path={source.pdf_path} projectId={projectId} title={source.title}>{label}</PdfPathLink>;
  }
  return href ? <a href={href} target="_blank" rel="noreferrer">{label}</a> : <span>{label}</span>;
}

const clock = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

function TimelineRow({ step, projectId, hidden }: { step: HypothesisStage; projectId: string; hidden: boolean }) {
  const label = hypothesisStageLabel(step.phase);
  const timestamp = step.started_at ?? step.finished_at;
  const time = typeof timestamp === "number" ? new Date(timestamp * 1000) : undefined;
  const validTime = time && Number.isFinite(time.getTime()) ? time : undefined;
  const hasDetails = Boolean(step.details?.length || step.sources?.length);
  return <li className={researchStyles.timelineRow} hidden={hidden}>
    <span className={researchStyles.timelineDot} data-status={step.status} aria-hidden="true" />
    <div className={researchStyles.timelineContent}>
      <div className={researchStyles.timelineHeading}>
        <strong>{label}</strong>
        <span className={styles.pill} data-status={step.status}>{statusLabels[step.status]}</span>
        {validTime && <time dateTime={validTime.toISOString()}>{clock.format(validTime)}</time>}
      </div>
      {step.summary && <p>{step.summary}</p>}
      {hasDetails && <details>
        <summary aria-label={`查看${label}的详情`}>查看详情</summary>
        {Boolean(step.details?.length) && <ul className={styles.deepMembers}>
          {step.details?.map((item, index) => <li key={index}>{item}</li>)}
        </ul>}
        {Boolean(step.sources?.length) && <ul className={styles.deepFieldSources} aria-label="证据出处">
          {step.sources?.map((source) => <li key={source.id}><SourceLink source={source} projectId={projectId} /></li>)}
        </ul>}
      </details>}
    </div>
  </li>;
}

export function HypothesisTimeline({ steps, projectId }: { steps: HypothesisStage[]; projectId: string }) {
  const [showOlder, setShowOlder] = useState(false);
  const active = steps.filter((step) => step.status === "running");
  const firstActive = steps.findIndex((step) => step.status === "running");
  const collapseBefore = firstActive === -1 ? steps.length - 5 : Math.min(steps.length - 5, firstActive);
  const olderCount = Math.max(0, collapseBefore);
  return <section id="hypothesis-timeline" className={`${styles.panel} ${researchStyles.timelinePanel}`} aria-labelledby="hypothesis-timeline-title">
    <div className={styles.sectionTop}>
      <h2 id="hypothesis-timeline-title">研讨执行过程</h2>
      <span className={styles.help}>{steps.length} 个步骤</span>
    </div>
    {active.length > 0 && <p className={researchStyles.live} role="status">
      正在执行 · {active.map((step) => hypothesisStageLabel(step.phase)).join("、")}
    </p>}
    {olderCount > 0 && <button type="button" className={`${styles.textButton} ${researchStyles.earlierSteps}`}
      aria-expanded={showOlder} aria-controls="hypothesis-timeline-steps" onClick={() => setShowOlder((previous) => !previous)}>
      {showOlder ? "收起更早的步骤" : `展开更早的 ${olderCount} 个步骤`}
    </button>}
    <ol className={researchStyles.timeline} id="hypothesis-timeline-steps">
      {steps.map((step, index) => <TimelineRow key={`${step.phase}:${step.started_at ?? step.finished_at ?? index}`} step={step}
        projectId={projectId} hidden={index < olderCount && !showOlder} />)}
    </ol>
  </section>;
}
