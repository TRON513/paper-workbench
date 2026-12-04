import { FormEvent, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { ArrowLeft, ArrowRight, BookOpen, ChevronDown, FolderOpen, Lightbulb, Search, Waypoints } from "lucide-react";

import { errorMessage, jsonOptions, projectPath, request } from "./api";
import type { Memory, PaperOrganizing, PaperVersion, ReadingStatus } from "./api";
import { LibraryPaper, readingStatuses } from "./library-paper";
import { PaperImport } from "./paper-import";
import type { useResource } from "./use-project-resource";
import { ZoteroImport } from "./zotero-import";
import library from "./paper-library.module.css";
import styles from "./workspace.module.css";

const paperPageSize = 12;

function MemoryPanel({ projectId, memories, update }: {
  projectId: string;
  memories: Memory[];
  update: Dispatch<SetStateAction<Memory[]>>;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const path = projectPath(projectId) + "/memories";

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !text.trim()) return;
    setError("");
    setBusy(true);
    try {
      const entry = await request<Memory>(path, jsonOptions("POST", { text: text.trim() }));
      update((previous) => [entry, ...previous.filter((item) => item.id !== entry.id)]);
      setText("");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function setMemory(id: string, state: "confirmed" | "revoked") {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const entry = await request<Memory>(path + "/" + id, jsonOptions("PATCH", { state }));
      update((previous) => previous.map((item) => item.id === id ? entry : item));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className={library.tool}>
      <summary className={library.toolSummary}>
        <Lightbulb size={17} aria-hidden="true" />
        <span>项目记忆{memories.length ? "（" + memories.length + "）" : ""}</span>
        <ChevronDown size={15} aria-hidden="true" />
      </summary>
      <p className={styles.help}>确认后的项目约定会随新任务保存，并可在模型模式中引用。</p>
      <form onSubmit={save} className={styles.stack}>
        <label>项目约定<textarea value={text} rows={2} required maxLength={240} placeholder="例如比较结果时记录数据集版本和指标定义。"
          onChange={(event) => setText(event.currentTarget.value)} /></label>
        <button type="submit" disabled={busy || !text.trim()}>保存到候选</button>
      </form>
      {memories.length > 0 && (
        <ul className={styles.memoryList}>
          {memories.map((entry) => (
            <li key={entry.id}>
              <p>{entry.text}</p>
              <div className={styles.actions}>
                <span className={styles.help}>{entry.state === "confirmed" ? "已确认" : entry.state === "revoked" ? "已撤销" : "待确认"}</span>
                {entry.state === "candidate" && <button type="button" disabled={busy} onClick={() => void setMemory(entry.id, "confirmed")}>确认</button>}
                {entry.state !== "revoked" && <button type="button" disabled={busy} onClick={() => void setMemory(entry.id, "revoked")}>撤销</button>}
              </div>
            </li>
          ))}
        </ul>
      )}
      {error && <p role="alert" className={styles.error}>{error}</p>}
    </details>
  );
}

export function PaperLibrary({
  projectId, projectName, hidden, papers, memories, selected, maxSelection, togglePaper, onImported, openResearch, openMethodTree,
}: {
  projectId: string;
  projectName: string;
  hidden: boolean;
  papers: ReturnType<typeof useResource<PaperVersion>>;
  memories: ReturnType<typeof useResource<Memory>>;
  selected: string[];
  maxSelection: number;
  togglePaper: (id: string) => void;
  onImported: (paper: PaperVersion) => void;
  openResearch: () => void;
  openMethodTree?: () => void;
}) {
  const versions = papers.items;
  const [libraryQuery, setLibraryQuery] = useState("");
  const [libraryFilter, setLibraryFilter] = useState<"all" | "selected" | "zotero">("all");
  const [statusFilter, setStatusFilter] = useState<ReadingStatus | "">("");
  const [tagFilter, setTagFilter] = useState("");
  const [libraryPage, setLibraryPage] = useState(0);
  const selectedIds = new Set(selected);
  const groups = new Map<string, PaperVersion[]>();
  for (const version of versions) {
    const group = groups.get(version.paper_id);
    if (group) group.push(version);
    else groups.set(version.paper_id, [version]);
  }
  const labelsByKey = new Map<string, string>();
  for (const [latest] of groups.values()) {
    for (const label of latest.tags ?? []) {
      const key = label.toLowerCase();
      if (!labelsByKey.has(key)) labelsByKey.set(key, label);
    }
  }
  const tagOptions = [...labelsByKey].sort((left, right) => left[1].localeCompare(right[1], "zh-CN"));
  const effectiveTag = labelsByKey.has(tagFilter) ? tagFilter : "";
  const searchTerms = libraryQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const matchingPapers = Array.from(groups.values()).flatMap((group) => {
    const [latest, ...history] = group;
    const zotero = group.some((version) => !!version.zotero_sources?.length);
    if (libraryFilter === "selected" && !group.some((version) => selectedIds.has(version.id))) return [];
    if (libraryFilter === "zotero" && !zotero) return [];
    if (statusFilter && (latest.reading_status ?? "unread") !== statusFilter) return [];
    if (effectiveTag && !latest.tags?.some((tag) => tag.toLowerCase() === effectiveTag)) return [];
    function matches(version: PaperVersion) {
      const metadata = [
        version.title, version.bibtex_key, version.source_url, version.sha256, version.year, version.venue,
        version.doi, version.arxiv_id, ...(version.authors ?? []), ...(latest.tags ?? []),
      ].join(" ").toLowerCase();
      return searchTerms.every((term) => metadata.includes(term));
    }
    const latestMatches = matches(latest);
    const matchedHistory = new Set(latestMatches ? [] : history.filter(matches).map((version) => version.id));
    return latestMatches || matchedHistory.size ? [{ group, zotero, matchedHistory }] : [];
  });
  const lastLibraryPage = Math.max(0, Math.ceil(matchingPapers.length / paperPageSize) - 1);
  const currentLibraryPage = Math.min(libraryPage, lastLibraryPage);
  const firstPaper = currentLibraryPage * paperPageSize;
  const visiblePapers = matchingPapers.slice(firstPaper, firstPaper + paperPageSize);
  const hasFilters = !!(searchTerms.length || libraryFilter !== "all" || statusFilter || effectiveTag);

  function resetFilters() {
    setLibraryQuery("");
    setLibraryFilter("all");
    setStatusFilter("");
    setTagFilter("");
    setLibraryPage(0);
  }

  function organize({ paper_id, ...metadata }: PaperOrganizing) {
    papers.setItems((previous) => previous.map((version) =>
      version.paper_id === paper_id ? { ...version, ...metadata } : version));
  }

  return (
      <div className={styles.workspaceView} hidden={hidden}>
        <div className={styles.viewTitle + " " + library.pageHeader}>
          <div><span className={styles.viewEyebrow}>{projectName}</span><h1>文献库</h1></div>
          <div className={styles.actions}>
            {openMethodTree && <button type="button" onClick={openMethodTree}><Waypoints size={16} aria-hidden="true" />方法图谱</button>}
            <button type="button" className={styles.primary} onClick={openResearch} disabled={!selected.length}>
              研究已选论文<ArrowRight size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <div className={library.layout}>
        <section id="project-library" className={library.catalog} aria-labelledby="papers-title">
          <header className={library.catalogHeader}>
            <div className={library.catalogHeading}><BookOpen size={17} aria-hidden="true" /><h2 id="papers-title">论文版本</h2></div>
            <span className={library.libraryCounts} aria-live="polite">
              {groups.size} 篇论文<span data-active={!!selected.length}>已选 {selected.length} / {maxSelection}</span>
            </span>
          </header>
          {papers.loading && <p className={styles.help} role="status">正在加载论文…</p>}
          {papers.error && <div className={styles.actions + " " + library.catalogNotice}><p className={styles.error} role="alert">{papers.error}</p>
            <button type="button" onClick={papers.retry}>重试论文列表</button></div>}
          {!papers.loading && !papers.error && !versions.length && (
            <div className={library.empty}>
              <FolderOpen size={29} aria-hidden="true" />
              <strong>文献库暂无论文</strong>
              <p>从 Zotero 导入文件夹或上传 PDF。</p>
            </div>
          )}
          {!!versions.length && (
            <div className={library.filters}>
              <label className={library.searchBox}>
                <span className={styles.screenReader}>检索论文元数据</span>
                <Search size={16} aria-hidden="true" />
                <input type="search" placeholder="搜索标题、作者或标识" value={libraryQuery}
                  onChange={(event) => { setLibraryQuery(event.currentTarget.value); setLibraryPage(0); }} />
              </label>
              <label>
                <span className={styles.screenReader}>筛选论文版本</span>
                <select value={libraryFilter} onChange={(event) => {
                  setLibraryFilter(event.currentTarget.value as typeof libraryFilter);
                  setLibraryPage(0);
                }}>
                  <option value="all">全部论文</option>
                  <option value="selected">仅已选</option>
                  <option value="zotero">来自 Zotero</option>
                </select>
              </label>
              <label>
                <span className={styles.screenReader}>按阅读状态筛选</span>
                <select value={statusFilter} onChange={(event) => {
                  setStatusFilter(event.currentTarget.value as typeof statusFilter);
                  setLibraryPage(0);
                }}>
                  <option value="">全部阅读状态</option>
                  {Object.entries(readingStatuses).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
              <label>
                <span className={styles.screenReader}>按标签筛选</span>
                <select value={effectiveTag} onChange={(event) => {
                  setTagFilter(event.currentTarget.value);
                  setLibraryPage(0);
                }}>
                  <option value="">全部标签</option>
                  {tagOptions.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                </select>
              </label>
            </div>
          )}
          {hasFilters && !!versions.length && (
            <div className={library.filterStatus}>
              <span className={styles.help} role="status">匹配 {matchingPapers.length} 篇论文</span>
              <button type="button" className={styles.textButton} onClick={resetFilters}>清除筛选</button>
            </div>
          )}
          {!!versions.length && !matchingPapers.length && (
            <div className={library.empty}>
              <Search size={25} aria-hidden="true" />
              <strong>没有符合筛选条件的论文</strong>
            </div>
          )}
          {!!visiblePapers.length && <ul className={library.rows}>
            {visiblePapers.map(({ group, zotero, matchedHistory }) => (
              <LibraryPaper key={group[0].paper_id} projectId={projectId} versions={group} zotero={zotero}
                selected={selectedIds} matchedHistory={matchedHistory} atLimit={selected.length >= maxSelection}
                toggle={togglePaper} onOrganized={organize} />
            ))}
          </ul>}
          {matchingPapers.length > paperPageSize && (
            <nav className={library.pagination} aria-label="论文分页">
              <span className={styles.help} aria-live="polite">第 {currentLibraryPage + 1} / {lastLibraryPage + 1} 页 · {matchingPapers.length} 篇论文</span>
              <div className={styles.actions}>
                <button type="button" onClick={() => setLibraryPage(currentLibraryPage - 1)} disabled={currentLibraryPage === 0}>
                  <ArrowLeft size={15} aria-hidden="true" />上一页
                </button>
                <button type="button" onClick={() => setLibraryPage(currentLibraryPage + 1)} disabled={currentLibraryPage === lastLibraryPage}>
                  下一页<ArrowRight size={15} aria-hidden="true" />
                </button>
              </div>
            </nav>
          )}
        </section>
        <aside className={library.aside} aria-labelledby="library-actions-title">
          <h2 id="library-actions-title">导入与管理</h2>
          <PaperImport key={projectId} projectId={projectId} onImported={onImported} />
          <ZoteroImport projectId={projectId} onImported={onImported} />
          {memories.error && <div className={styles.actions}><p className={styles.error} role="alert">{memories.error}</p>
            <button type="button" onClick={memories.retry}>重试项目记忆</button></div>}
          {memories.loading && <p className={styles.help} role="status">正在加载项目记忆…</p>}
          {!memories.error && !memories.loading && (
            <MemoryPanel projectId={projectId} memories={memories.items} update={memories.setItems} />
          )}
        </aside>
        </div>
      </div>
  );
}
