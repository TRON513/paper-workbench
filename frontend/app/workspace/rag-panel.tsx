"use client";

import { ArrowUp, BookOpen, ChevronDown, History, Plus, SlidersHorizontal } from "lucide-react";
import { FormEvent, useEffect, useId, useRef, useState } from "react";

import { errorMessage, jsonOptions, projectPath, request } from "./api";
import type { Capabilities, ModelProfileId, PaperVersion, Retrieval } from "./api";
import { activeModelChoice, modelDisplay, modelProfile, ModelSelect } from "./model-choice";
import type { ModelChoice } from "./model-choice";
import { PdfLink } from "./pdf-link";
import chat from "./rag-panel.module.css";
import { skillConfiguration } from "./skill-library";
import styles from "./workspace.module.css";

type AnswerMode = "model" | "evidence";
type SearchScope = "latest" | "selected";
type Source = { id: string; version_id: string; title: string; page: number; quote: string };
type RagResult = {
  status: "answered" | "evidence_only" | "insufficient_evidence";
  retrieval: string;
  model: string | null;
  model_profile?: ModelProfileId | null;
  answer: Array<{ text: string; source_ids: string[] }>;
  sources: Source[];
  fallback_reason?: string | null;
};
type SavedAnswer = {
  question: string;
  result: RagResult;
  versionIds: string[];
  scope: SearchScope;
  mode: AnswerMode;
  retrieval: Retrieval;
};
const historyLimit = 8;

const exampleQuestions = [
  { label: "方法对比", question: "对比这些论文的核心方法。它们各自解决了什么问题，采用了什么机制，又依赖哪些假设？" },
  { label: "实验设置", question: "梳理这些论文使用的数据集、评测指标和基线。哪些结果可以直接对比，哪些实验设置需要先对齐？" },
  { label: "开放问题", question: "对比这些论文的方法和实验局限。现有评测留下了哪些开放问题？请区分原文结论和待验证假设。" },
];

const statusLabels: Record<RagResult["status"], string> = {
  answered: "已生成带引用的回答",
  evidence_only: "已返回原文证据",
  insufficient_evidence: "证据不足",
};

const fallbackLabels: Record<string, string> = {
  model_unavailable: "模型暂不可用，已保留检索到的原文。",
  model_unconfigured: "模型尚未配置，已保留检索到的原文。",
  model_response_invalid: "模型输出或引用没有通过校验，已保留原文。",
  model_insufficient_evidence: "模型判定现有片段不足以支撑答案。",
};

function retrievalLabel(retrieval: string) {
  if (retrieval === "hybrid") return "混合检索";
  if (retrieval === "keyword") return "关键词检索";
  if (retrieval.startsWith("keyword_fallback")) return "关键词检索（混合检索暂不可用）";
  return retrieval;
}

function RagAnswer({ projectId, result }: { projectId: string; result: RagResult }) {
  const resultId = useId();
  const sourcePanel = useRef<HTMLDetailsElement>(null);
  const sourceNumbers = new Map(result.sources.map((source, index) => [source.id, index + 1]));
  const answer = result.answer.flatMap((sentence) => {
    const references = [...new Set(sentence.source_ids)].map((source) => sourceNumbers.get(source));
    return references.length && references.every((reference) => reference !== undefined) ? [{ ...sentence, references }] : [];
  });
  const answerShown = result.status === "answered" && answer.length > 0;
  const status = result.status === "answered" && !answerShown ? "evidence_only" : result.status;

  return (
    <article className={chat.answer} aria-labelledby={resultId + "-answer"}>
      <div className={chat.answerStatus} role="status">
        <strong id={resultId + "-answer"}>{statusLabels[status]}</strong>
        <span className={styles.help}>{retrievalLabel(result.retrieval)}{
          result.model ? " · " + modelDisplay(result.model, result.model_profile) : ""
        }</span>
      </div>
      {result.fallback_reason && <p className={styles.help}>
        {fallbackLabels[result.fallback_reason] ?? "回答生成降级，以下为保留的原文证据。"}
      </p>}
      {answerShown && (
        <div className={chat.prose}>
          {answer.map((sentence, index) => (
            <p key={index}>
              {sentence.text}{" "}
              {sentence.references.map((number) => (
                <a key={number} href={"#" + resultId + "-source-" + number} className={chat.citation}
                  aria-label={"定位到引用 " + number} onClick={(event) => {
                    if (event.button !== 0 || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
                    event.preventDefault();
                    if (sourcePanel.current) sourcePanel.current.open = true;
                    document.getElementById(resultId + "-source-" + number)?.focus();
                  }}>[{number}]</a>
              ))}
            </p>
          ))}
        </div>
      )}
      {status === "insufficient_evidence" && result.fallback_reason !== "model_insufficient_evidence" && <p className={styles.help}>
        {result.sources.length ? "现有原文片段不足以支撑答案。" : "在所选范围内未找到能用于回答的原文。可缩短问题或调整检索范围。"}
      </p>}
      {result.sources.length > 0 && (
        <details className={chat.evidence} ref={sourcePanel} open>
          <summary><BookOpen size={16} aria-hidden="true" />原文引用（{result.sources.length}）<ChevronDown size={15} aria-hidden="true" /></summary>
          <ol className={chat.sources} aria-label="原文引用">
            {result.sources.map((source, index) => (
              <li id={resultId + "-source-" + (index + 1)} key={source.id} tabIndex={-1}>
                <div className={styles.sectionTop}>
                  <strong>[{index + 1}] {source.title}</strong>
                  <PdfLink projectId={projectId} versionId={source.version_id} page={source.page} title={source.title}>
                    PDF 第 {source.page} 页
                  </PdfLink>
                </div>
                <blockquote>{source.quote}</blockquote>
              </li>
            ))}
          </ol>
        </details>
      )}
    </article>
  );
}

export function answerHistoryKey(projectId: string): string {
  return "paper-workbench:q-and-a:v1:" + projectId;
}

export function RagPanel({
  projectId, capabilities, selected, versions, onDiscuss, openLibrary,
}: {
  projectId: string;
  capabilities: Capabilities | undefined;
  selected: string[];
  versions: (Pick<PaperVersion, "id" | "paper_id"> & Partial<Pick<PaperVersion, "searchable_pages">>)[];
  onDiscuss?: (question: string, versionIds: string[]) => void;
  openLibrary?: () => void;
}) {
  const [question, setQuestion] = useState("");
  const [modelChoice, setModelChoice] = useState<ModelChoice>();
  const [retrieval, setRetrieval] = useState<Retrieval>("keyword");
  const [scope, setScope] = useState<SearchScope>("latest");
  const [historicalScope, setHistoricalScope] = useState<string[]>();
  const [outcome, setOutcome] = useState<SavedAnswer>();
  const [history, setHistory] = useState<SavedAnswer[]>([]);
  const historyRef = useRef<SavedAnswer[]>([]);
  const [pendingQuestion, setPendingQuestion] = useState("");
  const [error, setError] = useState("");
  const activeRequest = useRef<AbortController | null>(null);
  const historyMenu = useRef<HTMLDetailsElement>(null);
  const questionInput = useRef<HTMLTextAreaElement>(null);
  const questionId = useId();
  const busy = pendingQuestion.length > 0;
  const chosenModel = activeModelChoice(capabilities, modelChoice);
  const mode: AnswerMode = chosenModel === "none" ? "evidence" : "model";
  const scopeVersions = historicalScope ?? selected;
  const hasPapers = versions.length > 0;
  const emptyScope = scope === "selected" ? !scopeVersions.length : !hasPapers;
  const welcomeShown = !(outcome || busy || error);
  const seenPapers = new Set<string>();
  const showExamples = welcomeShown && !question.trim() && versions.some((version) => {
    if (scope === "selected") return scopeVersions.includes(version.id) && (version.searchable_pages ?? 0) > 0;
    // The library returns versions newest first, which matches the default RAG scope.
    if (seenPapers.has(version.paper_id)) return false;
    seenPapers.add(version.paper_id);
    return (version.searchable_pages ?? 0) > 0;
  });
  const storageKey = answerHistoryKey(projectId);
  const discussionVersions = new Set(outcome?.versionIds);
  const discussionPaperCount = new Set(versions.filter((version) => discussionVersions.has(version.id))
    .map((version) => version.paper_id)).size;
  const { min, max } = skillConfiguration.paper_discussion;
  const canDiscuss = discussionPaperCount === outcome?.versionIds.length && discussionPaperCount >= min && discussionPaperCount <= max;
  const selectedProfile = capabilities?.models?.find((profile) => profile.id === chosenModel);
  const scopeLabel = scope === "latest" ? "项目全部论文" : `已选 ${scopeVersions.length} 个版本`;
  const modeLabel = mode === "evidence" ? "仅查原文" : selectedProfile?.label ?? capabilities?.model ?? "模型回答";

  useEffect(() => {
    try {
      const stored: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
      if (Array.isArray(stored)) {
        const saved: SavedAnswer[] = stored.slice(0, historyLimit).filter((item) =>
          item && typeof item.question === "string" && Array.isArray(item.versionIds) &&
          Array.isArray(item.result?.answer) && Array.isArray(item.result?.sources));
        historyRef.current = saved;
        setHistory(saved);
        if (saved[0]) restore(saved[0]);
      }
    } catch {
      // A browser can deny or clear local storage independently of Q&A.
    }
    return () => {
      activeRequest.current?.abort();
      activeRequest.current = null;
    };
  }, [storageKey]);

  function restore(saved: SavedAnswer) {
    setQuestion("");
    setScope(saved.scope);
    setHistoricalScope(saved.scope === "selected" ? saved.versionIds : undefined);
    // Viewing a past answer should never select a remote model for a new request.
    setModelChoice(saved.mode === "evidence" ? "none" : saved.result.model_profile ?? undefined);
    setRetrieval(saved.retrieval);
    setOutcome(saved);
    setError("");
  }

  function record(items: SavedAnswer[]) {
    historyRef.current = items;
    setHistory(items);
    try {
      if (items.length) localStorage.setItem(storageKey, JSON.stringify(items));
      else localStorage.removeItem(storageKey);
    } catch {
      // Keep the active session usable when persistent storage is unavailable.
    }
  }

  function startNewQuestion() {
    setQuestion("");
    setOutcome(undefined);
    setError("");
    setHistoricalScope(undefined);
    if (historyMenu.current) historyMenu.current.open = false;
    questionInput.current?.focus();
  }

  async function ask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const submittedQuestion = question.trim();
    if (!submittedQuestion || emptyScope || activeRequest.current) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    setQuestion("");
    setOutcome(undefined);
    setPendingQuestion(submittedQuestion);
    setError("");
    const submittedVersions = scope === "selected" ? scopeVersions : [];
    try {
      const answer = await request<RagResult>(projectPath(projectId) + "/rag/answer", {
        ...jsonOptions("POST", {
          question: submittedQuestion, mode, retrieval, model_profile: modelProfile(chosenModel),
          ...(scope === "selected" ? { version_ids: submittedVersions } : {}),
        }),
        signal: controller.signal,
      });
      if (!controller.signal.aborted) {
        const saved = {
          question: submittedQuestion,
          result: answer,
          versionIds: submittedVersions.length ? submittedVersions : [...new Set(answer.sources.map((source) => source.version_id))],
          scope, mode, retrieval,
        };
        setOutcome(saved);
        record([saved, ...historyRef.current].slice(0, historyLimit));
      }
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError(errorMessage(failure));
        setQuestion((draft) => draft || submittedQuestion);
      }
    } finally {
      if (!controller.signal.aborted) setPendingQuestion("");
      if (activeRequest.current === controller) activeRequest.current = null;
    }
  }

  return (
    <section className={chat.workspace} aria-labelledby="rag-title">
      <header className={chat.toolbar}>
        <h2 id="rag-title">论文全文问答</h2>
        <div className={chat.toolbarActions}>
          {history.length > 0 && (
            <details className={chat.history} ref={historyMenu}>
              <summary><History size={16} aria-hidden="true" />问答记录（{history.length}）</summary>
              <div className={chat.historyMenu}>
                <ul>
                  {history.map((saved, index) => (
                    <li key={index}>
                      <button className={styles.textButton} type="button" disabled={busy} aria-pressed={saved === outcome}
                        onClick={() => {
                          restore(saved);
                          if (historyMenu.current) historyMenu.current.open = false;
                          historyMenu.current?.querySelector("summary")?.focus();
                        }}>{saved.question}</button>
                    </li>
                  ))}
                </ul>
                <button type="button" disabled={busy} onClick={() => record([])}>清空问答记录</button>
              </div>
            </details>
          )}
          <button type="button" className={styles.textButton} disabled={busy || (!outcome && !question && !error)} onClick={startNewQuestion}>
            <Plus size={16} aria-hidden="true" />新问题
          </button>
        </div>
      </header>
      <div className={chat.thread}>
        {welcomeShown && (
          <div className={chat.welcome}>
            <BookOpen size={28} strokeWidth={1.5} aria-hidden="true" />
            <h3>从文献里找答案</h3>
            <p>按项目检索论文全文，并回到 PDF 原页核对引用。</p>
          </div>
        )}
        {(outcome || busy) && <p className={chat.question}>{outcome?.question ?? pendingQuestion}</p>}
        {busy && <p className={chat.progress} role="status">正在检索 PDF 原文。{retrieval === "hybrid" && "首次混合检索会构建向量索引，耗时取决于论文数量。"}</p>}
        {error && <p className={styles.error} role="alert">{error}</p>}
        {outcome && (
          <>
            <RagAnswer projectId={projectId} result={outcome.result} />
            <div className={styles.actions}>
              <button className={styles.textButton} type="button" onClick={() => {
                restore(outcome);
                setQuestion(outcome.question);
                questionInput.current?.focus();
              }}>编辑问题</button>
              {onDiscuss && canDiscuss &&
                <button type="button" onClick={() => onDiscuss(outcome.question, outcome.versionIds)}>用此问题发起多论文讨论</button>}
            </div>
          </>
        )}
      </div>
      <form className={chat.compose} onSubmit={ask}>
        <div className={chat.composeBox}>
          <label className={styles.screenReader} htmlFor={questionId}>全文问题</label>
          <textarea id={questionId} ref={questionInput} value={question} required maxLength={1600} rows={2}
            placeholder="问问这些论文的方法、实验或结论…"
            onKeyDown={(event) => {
              if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
              event.preventDefault();
              if (!busy && !emptyScope && question.trim()) event.currentTarget.form?.requestSubmit();
            }}
            onChange={(event) => setQuestion(event.currentTarget.value)} />
          <div className={chat.composeToolbar}>
            <details className={chat.controls}>
              <summary aria-label="检索设置">
                <SlidersHorizontal size={15} aria-hidden="true" />检索设置
                <span className={chat.context} title={`${scopeLabel} · ${modeLabel}`}>{scopeLabel} · {modeLabel}</span>
                <ChevronDown size={14} aria-hidden="true" />
              </summary>
              <div className={chat.options}>
                <label>检索范围
                  <select value={scope} disabled={busy} onChange={(event) => {
                    setScope(event.currentTarget.value as SearchScope);
                    setHistoricalScope(undefined);
                  }}>
                    <option value="latest">项目全部论文（各取最新版本）</option>
                    <option value="selected">{historicalScope ? "历史范围" : "已选版本"}（{scopeVersions.length}）</option>
                  </select>
                </label>
                <label>问答检索方式
                  <select value={retrieval} disabled={busy} onChange={(event) => setRetrieval(event.currentTarget.value as Retrieval)}>
                    <option value="keyword">关键词检索</option>
                    <option value="hybrid" disabled={!capabilities?.hybrid_configured}>
                      {capabilities?.hybrid_configured ? "混合检索" : "混合检索（未配置）"}
                    </option>
                  </select>
                </label>
                <ModelSelect label="回答模式" offlineLabel="仅查原文" capabilities={capabilities}
                  choice={chosenModel} onChange={setModelChoice} disabled={busy} />
              </div>
            </details>
            <button className={styles.primary + " " + chat.send} type="submit" aria-label="查询论文全文"
              title="查询论文全文" disabled={busy || emptyScope || !question.trim()}>
              <ArrowUp size={18} aria-hidden="true" />
            </button>
          </div>
        </div>
        {selectedProfile?.kind === "api" && <p className={chat.disclosure}>远程模型会处理问题及取证所需的论文摘录。</p>}
        {showExamples && (
          <div className={chat.examples} aria-label="提问示例" role="group">
            {exampleQuestions.map((example) => (
              <button type="button" key={example.label} onClick={() => {
                setQuestion(example.question);
                questionInput.current?.focus();
              }}>{example.label}</button>
            ))}
          </div>
        )}
        {(emptyScope || historicalScope || (openLibrary && (scope === "selected" || !hasPapers))) && <div className={styles.actions}>
          {emptyScope && <span className={styles.help}>{scope === "selected" ? "先从论文库选择版本。" : "先导入论文 PDF。"}</span>}
          {historicalScope && <button type="button" className={styles.textButton}
            onClick={() => setHistoricalScope(undefined)}>采用当前已选版本</button>}
          {openLibrary && (scope === "selected" || !hasPapers) &&
            <button type="button" className={styles.textButton} onClick={openLibrary}>管理论文范围</button>}
        </div>}
      </form>
    </section>
  );
}
