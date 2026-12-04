import { useState } from "react";

import { runStatuses, skills } from "./api";
import type { PaperVersion, RunStatus, RunSummary } from "./api";
import { RunPanel, StatusPill } from "./run-panel";
import type { useResource } from "./use-project-resource";
import styles from "./workspace.module.css";

const dateFormatter = new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "short" });

export function ResultsView({
  projectId, projectName, history, runId, versions, updateStatus, openRun, openResearch, onRegenerateSurvey,
}: {
  projectId: string;
  projectName: string;
  history: ReturnType<typeof useResource<RunSummary>>;
  runId: string;
  versions: PaperVersion[];
  updateStatus: (status: RunStatus) => void;
  openRun: (id: string) => void;
  openResearch: () => void;
  onRegenerateSurvey: (question: string, versionIds: string[]) => void;
}) {
  const runs = history.items;
  const [runQuery, setRunQuery] = useState("");
  const [runFilter, setRunFilter] = useState<RunStatus | "">("");
  const historyQuery = runQuery.trim().toLowerCase();
  const visibleRuns = runs.filter((run) => (!runFilter || run.status === runFilter)
    && (!historyQuery || (run.question + " " + (run.skill ? skills[run.skill] : "")).toLowerCase().includes(historyQuery)));
  return (
        <div className={styles.workspaceView}>
          <div className={styles.viewTitle}>
            <div><span className={styles.viewEyebrow}>{projectName}</span><h1>研究成果</h1></div>
            <button type="button" className={styles.primary} onClick={openResearch}>新建研究任务</button>
          </div>
          <div className={styles.resultsLayout}>
            <section className={styles.sidebar} aria-labelledby="history-title">
              <h2 id="history-title">运行记录</h2>
              {history.loading && <p className={styles.help} role="status">正在加载运行记录…</p>}
              {history.error && <div className={styles.actions}><p className={styles.error} role="alert">{history.error}</p>
                <button type="button" onClick={history.retry}>重试运行记录</button></div>}
              {runs.length > 0 && <>
                <label>搜索运行记录<input type="search" value={runQuery}
                  onChange={(event) => setRunQuery(event.currentTarget.value)} placeholder="研究问题或技能" /></label>
                <label>运行状态
                  <select value={runFilter} onChange={(event) => setRunFilter(event.currentTarget.value as RunStatus | "")}>
                    <option value="">全部状态</option>
                    {Object.entries(runStatuses).map(([status, label]) => <option key={status} value={status}>{label}</option>)}
                  </select>
                </label>
              </>}
              {!history.loading && !history.error && !visibleRuns.length && (
                <p className={styles.help}>{runs.length ? "没有符合筛选条件的运行记录。" : "完成第一个研究任务后，在这里查看报告。"}</p>
              )}
              <ul className={styles.history}>
                {visibleRuns.map((item) => (
                  <li key={item.id}>
                    <button type="button" onClick={() => openRun(item.id)} aria-pressed={item.id === runId}>
                      <span>{item.question}</span><StatusPill status={item.status} />
                    </button>
                    <small className={styles.runListMeta}>{item.skill ? skills[item.skill] + " · " : ""}
                      {dateFormatter.format(item.created_at * 1000)}</small>
                  </li>
                ))}
              </ul>
            </section>
            <div id="run-result" className={styles.resultMain} tabIndex={-1}>
              {runId
                ? <RunPanel key={runId} projectId={projectId} runId={runId} versions={versions} onStatus={updateStatus}
                  onRegenerateSurvey={onRegenerateSurvey} />
                : <section className={styles.panel}><h2>证据报告</h2>
                  <p className={styles.help}>选择一条运行记录，查看研究结论和原文证据。</p></section>}
            </div>
          </div>
        </div>
  );
}
