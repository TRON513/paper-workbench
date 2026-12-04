import { useId, useRef, useState } from "react";
import type { FormEvent } from "react";

import { errorMessage, jsonOptions, paperPath, request } from "./api";
import type { PaperOrganizing, PaperVersion, ReadingStatus } from "./api";
import { ExternalLink } from "./workbench-icons";
import library from "./paper-library.module.css";
import { PdfLink } from "./pdf-link";
import styles from "./workspace.module.css";

export const readingStatuses: Record<ReadingStatus, string> = {
  unread: "未读",
  reading: "阅读中",
  read: "已读",
};

const bibliographyFields = [
  ["venue", "期刊或会议"],
  ["doi", "DOI"],
  ["arxiv_id", "arXiv ID"],
  ["source_url", "来源链接"],
  ["bibtex_key", "BibTeX 引用键"],
] as const;

function textValue(form: FormData, key: string) {
  return String(form.get(key) ?? "").trim();
}

function lines(form: FormData, key: string) {
  return textValue(form, key).split(/\r?\n/).map((value) => value.trim()).filter(Boolean);
}

function changed(form: FormData, key: string, previous: string | undefined | null) {
  return String(form.get(key) ?? "").replace(/\r\n?/g, "\n") !== (previous ?? "").replace(/\r\n?/g, "\n");
}

function equalLists(left: string[], right: string[]) {
  return left.length === right.length && left.every((value, index) => value === right[index]);
}

function VersionRow({ projectId, version, selected, atLimit, toggle, roleLabel }: {
  projectId: string;
  version: PaperVersion;
  selected: boolean;
  atLimit: boolean;
  toggle: (id: string) => void;
  roleLabel?: string;
}) {
  const shortHash = version.sha256.slice(0, 7);
  const versionIdentity = roleLabel ? roleLabel + " " + shortHash : "";
  return (
    <div className={styles.paperVersion + " " + library.versionRow}>
      <label>
        <input type="checkbox" checked={selected} disabled={!selected && atLimit}
          aria-label={versionIdentity ? version.title + " · " + versionIdentity : undefined}
          onChange={() => toggle(version.id)} />
        <span>{version.title}</span>
      </label>
      <div className={styles.paperMeta}>
        <span title={version.sha256}>
          {roleLabel && roleLabel + " · "}{version.searchable_pages} / {version.page_count} 页可检索 · <code>{shortHash}</code>
        </span>
      </div>
      <PdfLink className={library.pdfLink} projectId={projectId} versionId={version.id} title={version.title}
        aria-label={"打开 " + version.title + (versionIdentity ? " · " + versionIdentity : "") + " 的 PDF"}>
        PDF <ExternalLink size={12} aria-hidden="true" />
      </PdfLink>
    </div>
  );
}

export function LibraryPaper({
  projectId, versions, zotero, selected, matchedHistory, atLimit, toggle, onOrganized,
}: {
  projectId: string;
  versions: PaperVersion[];
  zotero: boolean;
  selected: ReadonlySet<string>;
  matchedHistory: ReadonlySet<string>;
  atLimit: boolean;
  toggle: (id: string) => void;
  onOrganized: (updated: PaperOrganizing) => void;
}) {
  const [latest, ...history] = versions;
  const tags = latest.tags ?? [];
  const readingStatus = latest.reading_status ?? "unread";
  const historyId = useId();
  const editorId = useId();
  const editButton = useRef<HTMLButtonElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [editing, setEditing] = useState<PaperVersion | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const visibleHistory = history.filter((version) => expanded || selected.has(version.id) || matchedHistory.has(version.id));
  const authors = latest.authors ?? [];
  const authorsLabel = authors.length > 3 ? authors.slice(0, 3).join("、") + " 等" : authors.join("、");
  const citation = [authorsLabel, latest.year, latest.venue].filter(Boolean).join(" · ");

  function edit() {
    setEditing(editing ? null : latest);
    setError("");
    setSaved(false);
  }

  function closeEditor() {
    setEditing(null);
    requestAnimationFrame(() => editButton.current?.focus());
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !editing) return;
    setError("");
    const form = new FormData(event.currentTarget);
    const nextTags = lines(form, "tags");
    if (nextTags.length > 20 || nextTags.some((tag) => Array.from(tag).length > 40)) {
      setError("每篇论文最多 20 个标签，每个标签最多 40 个字符。");
      return;
    }
    const patch: Partial<Omit<PaperOrganizing, "paper_id">> = {};
    const title = textValue(form, "title");
    if (!title) {
      setError("请填写论文标题。");
      return;
    }
    if (changed(form, "title", editing.title) && title !== editing.title) patch.title = title;
    const nextAuthors = lines(form, "authors");
    if (changed(form, "authors", editing.authors?.join("\n")) &&
        !equalLists(nextAuthors, editing.authors ?? [])) patch.authors = nextAuthors;
    const yearText = textValue(form, "year");
    const year = yearText ? Number(yearText) : null;
    if (year !== (editing.year ?? null)) patch.year = year;
    for (const key of [...bibliographyFields.map(([key]) => key), "abstract"] as const) {
      const value = textValue(form, key) || null;
      if (changed(form, key, editing[key]) && value !== (editing[key] ?? null)) patch[key] = value;
    }
    if (!equalLists(nextTags, editing.tags ?? [])) patch.tags = nextTags;
    const nextStatus = textValue(form, "reading_status") as ReadingStatus;
    if (nextStatus !== (editing.reading_status ?? "unread")) patch.reading_status = nextStatus;
    if (!Object.keys(patch).length) {
      closeEditor();
      return;
    }

    setBusy(true);
    try {
      const updated = await request<PaperOrganizing>(paperPath(projectId, latest.paper_id), jsonOptions("PATCH", patch));
      onOrganized(updated);
      closeEditor();
      setSaved(true);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className={library.row} data-checked={versions.some((version) => selected.has(version.id))}>
      <VersionRow projectId={projectId} version={latest} selected={selected.has(latest.id)}
        roleLabel={history.length ? "最新版本" : undefined} atLimit={atLimit} toggle={toggle} />
      {citation && <p className={styles.paperCitation + " " + library.rowInset} title={authors.join("、")}>{citation}</p>}
      {(latest.doi || latest.arxiv_id) && (
        <p className={styles.paperCitation + " " + library.rowInset}>
          {[latest.doi && "DOI " + latest.doi, latest.arxiv_id && "arXiv " + latest.arxiv_id].filter(Boolean).join(" · ")}
        </p>
      )}
      {latest.abstract && (
        <details className={styles.paperAbstract + " " + library.rowInset}>
          <summary>摘要</summary>
          <p>{latest.abstract}</p>
        </details>
      )}
      <div className={library.rowFooter + " " + library.rowInset}>
      <div className={styles.paperOrganization}>
        <span className={styles.pill} data-reading={readingStatus}>{readingStatuses[readingStatus]}</span>
        {zotero && <span className={styles.paperSource}>来源 · Zotero</span>}
        {tags.length > 0 && <ul className={styles.paperTags} aria-label="论文标签">
          {tags.map((tag) => <li key={tag}>{tag}</li>)}
        </ul>}
      </div>
      <div className={styles.paperActions}>
        {history.length > 0 && (
          <button type="button" className={styles.textButton} aria-expanded={expanded} aria-controls={historyId}
            onClick={() => setExpanded(!expanded)}>
            {expanded ? "折叠历史版本" : "历史版本（" + history.length + "）"}
          </button>
        )}
        <button type="button" className={styles.textButton} aria-expanded={!!editing} aria-controls={editorId}
          ref={editButton} aria-label={editing ? "收起整理 " + latest.title : "整理 " + latest.title}
          onClick={edit} disabled={busy}>
          {editing ? "收起整理" : "整理"}
        </button>
      </div>
      </div>
      {history.length > 0 && (
        <ul id={historyId} className={styles.paperHistory + " " + library.rowInset} aria-label="历史版本" hidden={!visibleHistory.length}>
          {visibleHistory.map((version) => (
            <li key={version.id}>
              <VersionRow projectId={projectId} version={version} selected={selected.has(version.id)}
                roleLabel="历史版本" atLimit={atLimit} toggle={toggle} />
            </li>
          ))}
        </ul>
      )}
      <form id={editorId} hidden={!editing} className={styles.paperEditor + " " + library.editor} onSubmit={save} aria-label={"整理 " + latest.title}>
        {editing && (
          <fieldset className={styles.paperEditorFields} disabled={busy}>
            <label className={styles.paperEditorWide}>标题<input name="title" defaultValue={editing.title} required autoFocus /></label>
            <label className={styles.paperEditorWide}>作者（每行一个）<textarea rows={3} name="authors" defaultValue={editing.authors?.join("\n")} /></label>
            <label>发表年份<input type="number" name="year" min={1000} max={9999} step={1} defaultValue={editing.year ?? ""} /></label>
            {bibliographyFields.map(([key, label]) => (
              <label key={key} className={key === "source_url" ? styles.paperEditorWide : undefined}>{label}
                <input name={key} inputMode={key === "source_url" ? "url" : undefined} defaultValue={editing[key] ?? ""} />
              </label>
            ))}
            <label className={styles.paperEditorWide}>摘要<textarea rows={4} name="abstract" defaultValue={editing.abstract ?? ""} /></label>
            <label className={styles.paperEditorWide}>标签（每行一个）<textarea rows={3} name="tags" defaultValue={editing.tags?.join("\n")} /></label>
            <label>阅读状态
              <select name="reading_status" defaultValue={editing.reading_status ?? "unread"}>
                {Object.entries(readingStatuses).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <button type="submit" className={styles.primary}>{busy ? "正在保存…" : "保存整理"}</button>
          </fieldset>
        )}
        {error && <p className={styles.error} role="alert">{error}</p>}
      </form>
      {saved && <p className={styles.statusText + " " + library.rowInset} role="status">已保存</p>}
    </li>
  );
}
