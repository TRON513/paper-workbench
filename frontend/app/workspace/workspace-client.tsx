"use client";

import { FormEvent, lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  errorMessage, jsonOptions, projectPath, request, skills,
} from "./api";
import type { Capabilities, Memory, PaperVersion, Project, Retrieval, Run, RunStatus, RunSummary } from "./api";
import { DeepResearchView } from "./deep-research-view";
import type { DeepResearchDraft } from "./deep-research-view";
import { HypothesisView } from "./hypothesis-view";
import type { HypothesisScope } from "./hypothesis-view";
import { methodTreeClient } from "./method-tree-api";
import { MethodTreeView } from "./method-tree-view";
import type { MethodTreeSnapshot } from "./method-tree-view";
import { activeModelChoice, modelProfile, ModelSelect } from "./model-choice";
import type { ModelChoice } from "./model-choice";
import { answerHistoryKey, RagPanel } from "./rag-panel";
import { PaperLibrary } from "./paper-library";
import { PdfReaderContext } from "./pdf-link";
import type { PdfTarget } from "./pdf-link";
import { ProjectPicker } from "./project-picker";
import { ResultsView } from "./results-view";
import { SkillLibrary, skillConfiguration } from "./skill-library";
import type { LaunchSkill, Scope, Workflow } from "./skill-library";
import { useResource } from "./use-project-resource";
import { locationHref, readLocation, views } from "./workspace-location";
import type { Location, View } from "./workspace-location";
import { ArrowRight, FileText, PanelLeft, workspaceIcons } from "./workbench-icons";
import styles from "./workspace.module.css";

const root = "/api/v1/projects";
const PdfReader = lazy(() => import("./pdf-reader").then((module) => ({ default: module.PdfReader })));
const navigation: { label: string; views: View[] }[] = [
  { label: "文献管理", views: ["library", "method-tree"] },
  { label: "科研工作流", views: ["research", "deep-research", "hypothesis", "results"] },
];

function ProjectWorkspace({
  projectId, projectName, runId, deepRunId, hypothesisRunId, hypothesisScope, view, anchor, capabilities, changeView, openRun, openDeepRun, openHypothesis,
  onDeepRecordDeleted, prepareDeepRun, onStarted,
}: {
  projectId: string;
  projectName: string;
  runId: string;
  deepRunId?: string;
  hypothesisRunId?: string;
  hypothesisScope: HypothesisScope;
  view: View;
  anchor?: string;
  capabilities: Capabilities | undefined;
  changeView: (view: View, anchor?: string) => void;
  openRun: (id: string) => void;
  openDeepRun: (id: string) => void;
  openHypothesis: (id: string, scope?: HypothesisScope) => void;
  onDeepRecordDeleted: (projectId: string, id: string) => void;
  prepareDeepRun: () => void;
  onStarted: (projectId: string, runId: string) => void;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [pdf, setPdf] = useState<(PdfTarget & { requestKey: number })>();
  const pdfOpener = useRef<HTMLElement | undefined>(undefined);
  const pdfPane = useRef<HTMLDivElement>(null);
  const pdfRequest = useRef(0);
  const openPdf = useCallback((target: PdfTarget, opener?: HTMLElement) => {
    pdfOpener.current = opener ?? (document.activeElement instanceof HTMLElement ? document.activeElement : undefined);
    setPdf({ ...target, requestKey: ++pdfRequest.current });
  }, []);
  const pdfContext = useMemo(() => ({ projectId, open: openPdf }), [projectId, openPdf]);
  const pdfRequestKey = pdf?.requestKey;
  useEffect(() => {
    const pane = pdfPane.current;
    if (pdfRequestKey === undefined || !pane) return;
    pane.focus({ preventScroll: true });
    if (getComputedStyle(pane).position === "relative") pane.scrollIntoView({ block: "start" });
  }, [pdfRequestKey]);

  function closePdf() {
    const pane = pdfPane.current;
    const restoreScroll = pane && getComputedStyle(pane).position === "relative";
    setPdf(undefined);
    const opener = pdfOpener.current;
    pdfOpener.current = undefined;
    if (opener?.isConnected && !opener.closest("[hidden], dialog:not([open])")) {
      opener.focus({ preventScroll: true });
      if (restoreScroll) requestAnimationFrame(() => opener.scrollIntoView({ block: "nearest" }));
    } else document.getElementById("workspace-main")?.focus({ preventScroll: true });
  }

  const [deepDraft, setDeepDraft] = useState<DeepResearchDraft>({ question: "", selectedOnly: false });
  const initialSelection = useRef(false);
  const selectInitial = useCallback((papers: PaperVersion[]) => {
    if (initialSelection.current) return;
    initialSelection.current = true;
    const first = papers[0];
    const second = first && papers.find((paper) => paper.paper_id !== first.paper_id);
    setSelected([first, second].flatMap((paper) => paper ? [paper.id] : []));
  }, []);
  const path = projectPath(projectId);
  const methodTree = useMemo(() => methodTreeClient(projectId), [projectId]);
  const papers = useResource<PaperVersion>(path + "/papers", selectInitial);
  const history = useResource<RunSummary>(path + "/runs");
  const memories = useResource<Memory>(path + "/memories");
  const { items: versions, setItems: setVersions } = papers;
  const { items: runs, setItems: setRuns } = history;
  const [skill, setSkill] = useState<LaunchSkill>("paper_review");
  const [questions, setQuestions] = useState<Partial<Record<LaunchSkill, string>>>({});
  const [scope, setScope] = useState<Scope>("selected");
  const [modelChoice, setModelChoice] = useState<ModelChoice>();
  const chosenModel = activeModelChoice(capabilities, modelChoice);
  const [retrieval, setRetrieval] = useState<Retrieval>("keyword");
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const retryKey = useRef<{ payload: string; key: string } | undefined>(undefined);
  const taskHeading = useRef<HTMLHeadingElement>(null);
  const moveFocus = useRef(false);
  const config = skillConfiguration[skill];
  const question = questions[skill] ?? (config.requireQuestion ? "" : config.question);
  const maxSelection = skillConfiguration.field_survey.max;
  const latestByPaper = new Map<string, string>();
  for (const version of versions) {
    if (!latestByPaper.has(version.paper_id)) latestByPaper.set(version.paper_id, version.id);
  }
  const latest = [...latestByPaper.values()];
  const launchesWithLatest = skill === "field_survey" && scope === "latest";
  const versionIds = launchesWithLatest ? latest : selected;
  const selectedPapers = versions.filter((version) => selected.includes(version.id));
  const paperCount = new Set(selectedPapers.map((version) => version.paper_id)).size;
  const requiresDistinctPapers = skill === "paper_discussion" || skill === "field_survey";
  const duplicateVersions = requiresDistinctPapers && !launchesWithLatest && selectedPapers.length !== paperCount;
  const validScope = versionIds.length >= config.min && versionIds.length <= config.max && !duplicateVersions;

  function researchBranch(branchPapers: MethodTreeSnapshot["papers"], branchName: string) {
    const ids = branchPapers.flatMap((paper) => paper.version_id ? [paper.version_id] : []);
    if (ids.some((id) => !versions.some((version) => version.id === id))) papers.retry();
    initialSelection.current = true;
    setSelected(ids);
    setDeepDraft((previous) => ({ ...previous, selectedOnly: true,
      question: `分析「${branchName}」分支的论文，逐篇梳理核心机制、贡献与实验设置，综合技术路线与可比较的结果，并注明证据缺口。` }));
    prepareDeepRun();
  }
  useEffect(() => {
    if (view === "ask" && anchor === "#rag-title") {
      document.getElementById("rag-title")?.scrollIntoView?.({ block: "start" });
    }
    if (view === "research" && moveFocus.current) {
      taskHeading.current?.focus();
      moveFocus.current = false;
    }
  }, [anchor, view, skill]);

  function chooseWorkflow(next: Workflow) {
    setError("");
    if (next === "rag") {
      changeView("ask");
      return;
    }
    if (next === skill && view === "research") taskHeading.current?.focus();
    else moveFocus.current = true;
    if (next !== skill) {
      setSkill(next);
      setScope(next === "field_survey" ? "latest" : "selected");
    }
  }

  function discussAnswer(nextQuestion: string, previousVersions: string[]) {
    const preferred = previousVersions.filter((id) => versions.some((version) => version.id === id));
    setSelected(preferred);
    setQuestions((previous) => ({ ...previous, paper_discussion: nextQuestion }));
    chooseWorkflow("paper_discussion");
    setScope("selected");
    changeView("research");
  }

  function regenerateSurvey(previousQuestion: string, previousVersions: string[]) {
    initialSelection.current = true;
    setSelected(previousVersions);
    setQuestions((previous) => ({ ...previous, field_survey: previousQuestion }));
    chooseWorkflow("field_survey");
    setScope("selected");
    setModelChoice(undefined);
    moveFocus.current = true;
    changeView("research");
  }

  function imported(item: PaperVersion) {
    setVersions((previous) => {
      const current = previous.find((version) => version.paper_id === item.paper_id);
      const next = {
        ...item,
        tags: current?.tags ?? item.tags,
        reading_status: current?.reading_status ?? item.reading_status,
      };
      const library = previous.map((version) => {
        if (version.id === next.id) return { ...version, ...next };
        if (version.paper_id !== next.paper_id) return version;
        return {
          ...version,
          title: item.title,
          authors: item.authors ?? version.authors,
          year: item.year === undefined ? version.year : item.year,
          venue: item.venue === undefined ? version.venue : item.venue,
          doi: item.doi === undefined ? version.doi : item.doi,
          arxiv_id: item.arxiv_id === undefined ? version.arxiv_id : item.arxiv_id,
          abstract: item.abstract === undefined ? version.abstract : item.abstract,
          source_url: item.source_url === undefined ? version.source_url : item.source_url,
          bibtex_key: item.bibtex_key === undefined ? version.bibtex_key : item.bibtex_key,
        };
      });
      return previous.some((version) => version.id === next.id) ? library : [next, ...library];
    });
    setSelected((previous) => previous.length >= maxSelection || previous.includes(item.id) ? previous : [...previous, item.id]);
  }

  const updateStatus = useCallback((status: RunStatus) => {
    setRuns((previous) => previous.map((item) => item.id === runId ? { ...item, status } : item));
  }, [runId, setRuns]);

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!question.trim() || !validScope || starting) return;
    setStarting(true);
    setError("");
    const body = {
      question: question.trim(), version_ids: versionIds, skill, retrieval,
      mode: chosenModel === "none" ? "offline" : "model",
      model_profile: modelProfile(chosenModel),
    };
    const payload = JSON.stringify(body);
    if (retryKey.current?.payload !== payload) {
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
      retryKey.current = { payload, key };
    }
    try {
      const run = await request<Run>(path + "/runs", jsonOptions("POST", body, { "Idempotency-Key": retryKey.current.key }));
      setRuns((previous) => [{
        id: run.id, status: run.status, created_at: run.created_at, question: body.question, skill,
      }, ...previous.filter((item) => item.id !== run.id)]);
      onStarted(projectId, run.id);
      retryKey.current = undefined;
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setStarting(false);
    }
  }

  const researchCount = latest.length;
  const completedCount = runs.filter((run) => run.status === "completed").length;
  const recentReport = runs.find((run) => run.status === "completed" || run.status === "awaiting_review");
  const scopeInfo = versionIds.length > config.max
    ? "当前范围超出 " + config.max + " 个版本，请缩小选择。"
    : duplicateVersions ? "此技能每篇论文只能选择一个版本。"
    : versionIds.length < config.min ? "请选择至少 " + config.min + " 个论文版本。"
    : "本次将锁定 " + versionIds.length + " 个论文版本。";

  return (
    <PdfReaderContext.Provider value={pdfContext}>
    <div className={styles.workArea} data-reading={!!pdf} data-view={view}>
    <main className={styles.workspaceContent} id="workspace-main" tabIndex={-1}>
      <PaperLibrary projectId={projectId} projectName={projectName} hidden={view !== "library"}
        papers={papers} memories={memories} selected={selected} maxSelection={maxSelection}
        togglePaper={(id) => setSelected((previous) => previous.includes(id) ? previous.filter((value) => value !== id) : [...previous, id])}
        onImported={imported} openResearch={() => {
          setScope("selected");
          setError("");
          moveFocus.current = true;
          changeView("research");
        }} openMethodTree={() => changeView("method-tree")} />
      {view === "method-tree" && (
        <MethodTreeView api={methodTree} onResearchBranch={researchBranch} onPrepareLibraryResearch={() => {
          setDeepDraft((previous) => ({ ...previous, selectedOnly: false,
            question: "梳理本项目全部论文各自的方法与主要贡献，按技术路线分组，并保留实验条件与 PDF 页级证据。" }));
          prepareDeepRun();
        }} onHypothesizeBranch={(methodNodeId) => openHypothesis("", { methodNodeId })} onOpenPaper={(paper) => {
          if (paper.version_id) openPdf({ versionId: paper.version_id, title: paper.title });
        }} />
      )}
      <div className={styles.askView} hidden={view !== "ask"}>
        <RagPanel projectId={projectId} capabilities={capabilities} selected={selected} versions={versions}
          openLibrary={() => changeView("library")} onDiscuss={discussAnswer} />
      </div>
      <div className={styles.workspaceView} hidden={view !== "research"}>
        <section className={styles.studioHero}>
          <div>
            <h1>科研工作室</h1>
            <p>选择研究任务，设定问题和文献范围。</p>
            {recentReport && <button type="button" className={styles.heroLink}
              onClick={() => openRun(recentReport.id)}>阅读最近报告 <ArrowRight size={16} aria-hidden="true" /></button>}
          </div>
          <dl className={styles.studioStats}>
            <div><dt>论文</dt><dd>{researchCount}</dd></div>
            <div><dt>近期运行</dt><dd>{runs.length}</dd></div>
            <div><dt>近期已复核</dt><dd>{completedCount}</dd></div>
          </dl>
        </section>
        <div className={styles.researchLayout}>
        <SkillLibrary active={skill} choose={chooseWorkflow} />
        <section id="task-launcher" className={styles.panel} aria-labelledby="new-task-title">
          <div className={styles.sectionTop}>
            <h2 id="new-task-title" ref={taskHeading} tabIndex={-1}>{skills[skill]}</h2>
            <span className={styles.help}>{config.min}–{config.max} 个论文版本</span>
          </div>
          <form onSubmit={start} className={styles.stack}>
            <label>研究问题
              <textarea value={question} rows={3} required maxLength={1600} placeholder={config.requireQuestion ? config.question : undefined}
                onChange={(event) => {
                  const value = event.currentTarget.value;
                  setQuestions((previous) => ({ ...previous, [skill]: value }));
                }} />
            </label>
            {skill === "field_survey" && (
              <label>综述范围
                <select value={scope} onChange={(event) => setScope(event.currentTarget.value as Scope)}>
                  <option value="latest">项目全部论文（各取最新版本，共 {latest.length} 篇）</option>
                  <option value="selected">仅用已选版本（{selected.length}）</option>
                </select>
              </label>
            )}
            {!launchesWithLatest && selectedPapers.length > 0 && (
              <details className={styles.selectedPapers} open>
                <summary>已选 {selectedPapers.length} 个版本 · {paperCount} 篇论文</summary>
                <ul>
                  {selectedPapers.map((paper) => (
                    <li key={paper.id}>
                      <span>{paper.title} <code>{paper.sha256.slice(0, 7)}</code></span>
                      <button type="button" className={styles.textButton}
                        aria-label={"移除 " + paper.title + " " + paper.sha256.slice(0, 7)}
                        onClick={() => setSelected((previous) => previous.filter((id) => id !== paper.id))}>移除</button>
                    </li>
                  ))}
                </ul>
              </details>
            )}
            <div className={styles.formRow}>
              <ModelSelect label="执行模式" offlineLabel="离线规则" capabilities={capabilities}
                choice={chosenModel} onChange={setModelChoice} disabled={starting} />
              <label>检索方式
                <select value={retrieval} onChange={(event) => setRetrieval(event.currentTarget.value as Retrieval)}>
                  <option value="keyword">关键词检索</option>
                  <option value="hybrid" disabled={!capabilities?.hybrid_configured}>混合检索{capabilities?.hybrid_configured ? "" : "（未配置）"}</option>
                </select>
              </label>
            </div>
            <div className={styles.actions}>
              <button className={styles.primary} type="submit" disabled={starting || !question.trim() || !validScope}>
                {starting ? "正在提交…" : config.action}
              </button>
              <span className={styles.help} role="status">{scopeInfo}</span>
              {(!validScope || !launchesWithLatest) &&
                <button type="button" className={styles.textButton} onClick={() => changeView("library")}>管理已选版本</button>}
            </div>
          </form>
          {error && <p className={styles.error} role="alert">{error}</p>}
        </section>
        </div>
      </div>
      {view === "deep-research" && (
        <DeepResearchView projectId={projectId} projectName={projectName} runId={deepRunId ?? ""}
          capabilities={capabilities} versions={versions} selected={selected} draft={deepDraft} setDraft={setDeepDraft} openRun={openDeepRun}
          onHypothesize={(sourceRunId) => openHypothesis("", { sourceRunId })}
          onRecordDeleted={onDeepRecordDeleted} openLibrary={() => changeView("library")} openMethodTree={() => changeView("method-tree")} />
      )}
      {view === "hypothesis" && (
        <HypothesisView projectId={projectId} projectName={projectName} runId={hypothesisRunId}
          scope={hypothesisScope} paperCount={latest.length} capabilities={capabilities}
          openRun={openHypothesis} resetScope={() => openHypothesis(hypothesisRunId ?? "", {})} />
      )}
      {view === "results" && (
        <ResultsView projectId={projectId} projectName={projectName} history={history}
          runId={runId} versions={versions} updateStatus={updateStatus} openRun={openRun}
          openResearch={() => changeView("research")} onRegenerateSurvey={regenerateSurvey} />
      )}
    </main>
    {pdf && (
      <div className={styles.readerPane} ref={pdfPane} tabIndex={-1} aria-label="论文原文">
        <Suspense fallback={<p className={styles.readerLoading} role="status">正在启动 PDF 阅读器…</p>}>
          <PdfReader key={pdf.versionId} projectId={projectId} versionId={pdf.versionId} title={
            pdf.title || versions.find((version) => version.id === pdf.versionId)?.title || "论文 PDF"
          } page={pdf.page} requestKey={pdf.requestKey} onClose={closePdf} />
        </Suspense>
      </div>
    )}
    </div>
    </PdfReaderContext.Provider>
  );
}

export default function WorkspacePage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [active, setActive] = useState<Location>({ projectId: "", runId: "", view: "ask" });
  const [navCollapsed, setNavCollapsed] = useState(false);
  const activeRef = useRef(active);
  const [capabilities, setCapabilities] = useState<Capabilities>();
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [projectNotice, setProjectNotice] = useState("");

  function navigate(next: Location, method: "pushState" | "replaceState" = "pushState") {
    activeRef.current = next;
    setActive(next);
    const current = window.location.search + window.location.hash;
    const href = locationHref(next);
    if (current !== href) window.history[method](null, "", href);
  }

  useEffect(() => {
    function restore() {
      const requested = readLocation();
      activeRef.current = requested;
      setActive(requested);
    }
    window.addEventListener("popstate", restore);
    window.addEventListener("hashchange", restore);
    return () => {
      window.removeEventListener("popstate", restore);
      window.removeEventListener("hashchange", restore);
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    request<Capabilities>(root + "/capabilities", options)
      .then((value) => { if (!options.signal.aborted) setCapabilities(value); })
      .catch(() => { if (!options.signal.aborted) setCapabilities({ model: null, hybrid_configured: false }); });
    request<Project[]>(root, options).then((items) => {
      if (options.signal.aborted) return;
      setProjects(items);
      const requested = readLocation();
      navigate({ ...requested, projectId: requested.projectId || items[0]?.id || "" }, "replaceState");
      setConnected(true);
      setError("");
    }).catch((failure) => {
      if (!options.signal.aborted) setError(errorMessage(failure));
    });
    return () => controller.abort();
  }, [reload]);

  function choose(projectId: string) {
    if (!projectId) return;
    setProjectNotice("");
    navigate({ projectId, runId: "", view: activeRef.current.view });
    window.scrollTo?.(0, 0);
  }

  function changeView(view: View, anchor?: string) {
    const current = activeRef.current;
    navigate({ ...current, view, anchor });
    if (current.view !== view && !anchor) document.getElementById("workspace-main")?.focus();
  }

  function openRun(runId: string) {
    navigate({ ...activeRef.current, runId, view: "results", anchor: undefined });
    requestAnimationFrame(() => document.getElementById("run-result")?.focus());
  }

  function openDeepRun(deepRunId: string) {
    navigate({ ...activeRef.current, deepRunId, view: "deep-research", anchor: undefined });
  }

  function openHypothesis(id: string, scope?: HypothesisScope) {
    const current = activeRef.current;
    navigate({
      ...current, view: "hypothesis", anchor: undefined, hypothesisRunId: id || undefined,
      hypothesisSourceId: scope ? scope.sourceRunId : current.hypothesisSourceId,
      hypothesisMethodId: scope ? scope.methodNodeId : current.hypothesisMethodId,
    });
    if (current.view !== "hypothesis") document.getElementById("workspace-main")?.focus();
  }

  function removeDeepRunLink(projectId: string, id: string) {
    const current = activeRef.current;
    if (current.projectId === projectId && current.deepRunId === id) {
      navigate({
        ...current, deepRunId: undefined,
        anchor: current.anchor === "#deep-task-progress" ? undefined : current.anchor,
      }, "replaceState");
    }
  }

  function prepareDeepRun() {
    openDeepRun("");
    document.getElementById("workspace-main")?.focus();
  }

  function started(projectId: string, runId: string) {
    const current = activeRef.current;
    if (current.projectId === projectId && current.view === "research") openRun(runId);
  }

  function projectDeleted(id: string) {
    try {
      localStorage.removeItem(answerHistoryKey(id));
    } catch {
      // Some browsers restrict local storage.
    }
    setProjects((previous) => previous.filter((item) => item.id !== id));
    setProjectNotice("项目已删除。");
    if (activeRef.current.projectId === id) {
      navigate({ projectId: projects.find((item) => item.id !== id)?.id ?? "", runId: "", view: "library" }, "replaceState");
    }
  }

  const project = projects.find((item) => item.id === active.projectId);
  const picker = (
    <ProjectPicker projects={projects} current={project?.id ?? ""} choose={choose} notice={projectNotice} added={(addedProject) => {
      setProjects((previous) => [addedProject, ...previous]);
      setProjectNotice("");
      navigate({ projectId: addedProject.id, runId: "", view: "library" });
    }} renamed={(updated) => {
      setProjects((previous) => previous.map((item) => item.id === updated.id ? updated : item));
      setProjectNotice("项目名称已更新。");
    }} deleted={projectDeleted} />
  );

  return (
    <div className={styles.shell} data-nav-collapsed={navCollapsed}>
      <a className={styles.skipLink} href="#workspace-main">跳到工作区</a>
      <aside className={styles.navigationRail} id="workspace-sidebar" aria-label="项目与导航" hidden={navCollapsed}>
        <a className={styles.wordmark} href="/"><span aria-hidden="true"><FileText size={17} /></span>Paper Workbench</a>
        {connected && project && (
          <>
            <div className={styles.projectBar}>{picker}</div>
            <nav className={styles.productNav} aria-label="工作台导航">
              <div className={styles.navGroup}>
                <a className={styles.askEntry} href={locationHref({ ...active, view: "ask", anchor: undefined })}
                  aria-current={active.view === "ask" ? "page" : undefined} onClick={(event) => {
                    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                    event.preventDefault();
                    changeView("ask");
                  }}><workspaceIcons.ask size={17} aria-hidden="true" />{views.ask}</a>
              </div>
              {navigation.map((group) => (
                <div className={styles.navGroup} key={group.label}>
                  <span>{group.label}</span>
                  {group.views.map((view) => {
                    const Icon = workspaceIcons[view];
                    return (
                      <a key={view} href={locationHref({ ...active, view, anchor: undefined })}
                        aria-current={view === active.view ? "page" : undefined}
                        onClick={(event) => {
                          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                          event.preventDefault();
                          changeView(view);
                        }}><Icon size={16} aria-hidden="true" />{views[view]}</a>
                    );
                  })}
                </div>
              ))}
            </nav>
          </>
        )}
      </aside>
      <div className={styles.workspaceColumn}>
        <header className={styles.contextBar}>
          <div className={styles.contextLocation}>
            <button type="button" className={styles.sidebarToggle} aria-controls="workspace-sidebar"
              aria-expanded={!navCollapsed} aria-label={navCollapsed ? "展开侧栏" : "收起侧栏"}
              onClick={() => setNavCollapsed((previous) => !previous)}><PanelLeft size={17} aria-hidden="true" /></button>
            <span title={project?.name}>{project?.name ?? "科研工作台"}</span>
            {project && <><span aria-hidden="true">/</span><strong>{views[active.view]}</strong></>}
          </div>
          <div className={styles.topActions}>
            <span className={styles.connection} data-ready={connected} role="status">
              {connected ? "API 已连接" : error ? "API 未连接" : "连接 API 中"}
            </span>
          </div>
        </header>
        {connected && project ? (
          <ProjectWorkspace key={project.id} projectId={project.id} projectName={project.name}
            runId={active.runId} deepRunId={active.deepRunId} view={active.view} anchor={active.anchor} capabilities={capabilities}
            hypothesisRunId={active.hypothesisRunId}
            hypothesisScope={{ sourceRunId: active.hypothesisSourceId, methodNodeId: active.hypothesisMethodId }}
            openHypothesis={(id, scope) => {
              if (activeRef.current.projectId === project.id) openHypothesis(id, scope);
            }}
            changeView={changeView} openRun={openRun} openDeepRun={openDeepRun} onDeepRecordDeleted={removeDeepRunLink}
            prepareDeepRun={prepareDeepRun} onStarted={started} />
        ) : (
          <main className={styles.onboarding} id="workspace-main" tabIndex={-1}>
            <section className={styles.hero}>
              <h1>科研证据工作台</h1>
              <p>按项目管理论文版本、原文证据和复核结果。</p>
            </section>
            {connected ? <div className={styles.panel}>
              {active.projectId && <p role="alert" className={styles.error}>此链接指向的项目不存在。请选择要打开的项目。</p>}
              {picker}
            </div> : (
              <div className={styles.panel}>
                {error ? <>
                  <p className={styles.error} role="alert">{error}</p>
                  <button type="button" onClick={() => { setError(""); setReload((count) => count + 1); }}>重新连接</button>
                </> : <p className={styles.help} role="status">正在加载项目…</p>}
              </div>
            )}
          </main>
        )}
      </div>
    </div>
  );
}
