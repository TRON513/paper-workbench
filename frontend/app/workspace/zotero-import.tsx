"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, ChevronDown, LibraryBig } from "lucide-react";

import { ApiError, errorMessage, jsonOptions, projectPath, request } from "./api";
import type { PaperVersion } from "./api";
import library from "./paper-library.module.css";
import styles from "./workspace.module.css";

type Item = { key: string; title: string; item_type: string; creators: string[]; year: string | null };
type Attachment = { key: string; title: string; filename: string | null };
type Page = { items: Item[]; next_start: number | null };
type Collection = { key: string; name: string; parent_key: string | null };
type Search = { query: string; collectionKey: string; start: number; precedingStarts: number[] };
type BatchEntry = {
  itemKey: string;
  title: string;
  attachment: Attachment;
  status: "pending" | "running" | "imported" | "failed";
  error?: string;
};
type PreviewAttachment = Attachment & { status: "imported" | "ready" };
type PreviewItem = Item & {
  collection_keys: string[];
  attachments: PreviewAttachment[];
  status: "ready" | "imported" | "missing_pdf" | "unavailable";
  error?: { code: string; message: string };
};
type CollectionPreview = { collection_key: string; collection_keys: string[]; items: PreviewItem[] };
const previewStatus: Record<PreviewItem["status"], string> = {
  ready: "可导入",
  imported: "已导入",
  missing_pdf: "无 PDF",
  unavailable: "无法读取",
};

function collectionName(collection: Collection, byKey: Map<string, Collection>): string {
  const names = [collection.name];
  const seen = new Set([collection.key]);
  let parent = collection.parent_key ? byKey.get(collection.parent_key) : undefined;
  while (parent && !seen.has(parent.key)) {
    seen.add(parent.key);
    names.unshift(parent.name);
    parent = parent.parent_key ? byKey.get(parent.parent_key) : undefined;
  }
  return names.join(" / ");
}

const zoteroErrors: Record<string, string> = {
  zotero_disabled: "Zotero 的本机 API 尚未开启。打开 Zotero → 设置 → 高级，勾选「允许此计算机上的其他应用程序与 Zotero 通讯」，然后重试。",
  zotero_unreachable: "无法连接本机 Zotero。启动 Zotero 桌面端并重试。",
  zotero_file_missing: "无法读取这份附件。请在 Zotero 中下载或重新链接 PDF，然后重试。",
  zotero_response: "Zotero 返回了无法读取的内容。请重启 Zotero 并重试。",
  zotero_version: "当前 Zotero 版本无法提供可核验的附件记录。请升级到 Zotero 10 或更新版本。",
  zotero_not_found: "Zotero 中的条目或附件已不存在，请重新搜索。",
  zotero_attachment_not_found: "PDF 不在此 Zotero 条目下，请重新选择附件。",
  zotero_library_changed: "导入时 Zotero 库已切换，请重新选择条目。",
  zotero_collection_not_found: "此 Zotero 文件夹已不可用，请重新选择或刷新文件夹列表。",
  zotero_file_too_large: "PDF 超出 50 MiB 上传限制。",
  paper_identity_conflict: "此附件的论文标识与项目中的已有记录冲突。请核对 DOI、arXiv ID 或 Zotero 条目。",
};

function zoteroError(failure: unknown) {
  return failure instanceof ApiError && failure.code
    ? zoteroErrors[failure.code] ?? failure.message
    : errorMessage(failure);
}

export function ZoteroImport({ projectId, onImported }: { projectId: string; onImported: (paper: PaperVersion) => void }) {
  const [opened, setOpened] = useState(false);
  const [query, setQuery] = useState("");
  const [collections, setCollections] = useState<Collection[]>([]);
  const [collectionError, setCollectionError] = useState("");
  const [collectionRetry, setCollectionRetry] = useState(0);
  const [search, setSearch] = useState<Search>({ query: "", collectionKey: "", start: 0, precedingStarts: [] });
  const [page, setPage] = useState<Page>();
  const [item, setItem] = useState<Item>();
  const [attachments, setAttachments] = useState<Attachment[]>();
  const [attachment, setAttachment] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadingAttachments, setLoadingAttachments] = useState(false);
  const [importing, setImporting] = useState(false);
  const [batch, setBatch] = useState<BatchEntry[]>([]);
  const [recursive, setRecursive] = useState(true);
  const [collectionPreview, setCollectionPreview] = useState<CollectionPreview>();
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const previewRequest = useRef<AbortController | null>(null);
  const importRequest = useRef<AbortController | null>(null);
  const [searchError, setSearchError] = useState("");
  const [attachmentError, setAttachmentError] = useState("");
  const [importError, setImportError] = useState("");
  const [message, setMessage] = useState("");
  const path = projectPath(projectId) + "/zotero";

  useEffect(() => () => {
    previewRequest.current?.abort();
    importRequest.current?.abort();
  }, []);

  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    setCollectionError("");
    request<{ collections: Collection[] }>(path + "/collections", { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setCollections(result.collections ?? []);
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setCollectionError(zoteroError(failure));
      });
    return () => controller.abort();
  }, [opened, path, collectionRetry]);

  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ q: search.query, start: String(search.start), limit: "20" });
    if (search.collectionKey) params.set("collection_key", search.collectionKey);
    setLoading(true);
    setSearchError("");
    request<Page>(path + "/items?" + params, { signal: controller.signal }).then((result) => {
      if (!controller.signal.aborted) setPage(result);
    }).catch((failure) => {
      if (!controller.signal.aborted) setSearchError(zoteroError(failure));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [opened, path, search]);

  useEffect(() => {
    if (!item) return;
    const controller = new AbortController();
    setLoadingAttachments(true);
    setAttachmentError("");
    request<{ attachments: Attachment[] }>(path + "/items/" + encodeURIComponent(item.key) + "/attachments", {
      signal: controller.signal,
    }).then((result) => {
      if (controller.signal.aborted) return;
      setAttachments(result.attachments);
      if (result.attachments.length === 1) setAttachment(result.attachments[0].key);
    }).catch((failure) => {
      if (!controller.signal.aborted) setAttachmentError(zoteroError(failure));
    }).finally(() => {
      if (!controller.signal.aborted) setLoadingAttachments(false);
    });
    return () => controller.abort();
  }, [item, path]);

  function chooseItem(next?: Item) {
    setItem(next);
    setAttachments(undefined);
    setLoadingAttachments(!!next);
    setAttachment("");
    setAttachmentError("");
    setImportError("");
    setMessage("");
  }

  function changeSearch(next: Search) {
    if (next.collectionKey !== search.collectionKey) clearCollectionPreview();
    chooseItem();
    setPage(undefined);
    setSearch(next);
  }

  function handleSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading || importing) return;
    if (collectionError) setCollectionRetry((count) => count + 1);
    changeSearch({ ...search, query: query.trim(), start: 0, precedingStarts: [] });
  }

  function postImport(itemKey: string, attachmentKey: string, signal: AbortSignal) {
    return request<{ version: PaperVersion; created: boolean }>(path + "/imports", { ...jsonOptions("POST", {
      item_key: itemKey, attachment_key: attachmentKey,
    }), signal });
  }

  function clearCollectionPreview() {
    previewRequest.current?.abort();
    previewRequest.current = null;
    setCollectionPreview(undefined);
    setPreviewLoading(false);
    setPreviewError("");
  }

  async function loadCollectionPreview() {
    if (importing || previewRequest.current || !search.collectionKey) return;
    const controller = new AbortController();
    previewRequest.current = controller;
    setPreviewLoading(true);
    setPreviewError("");
    setCollectionPreview(undefined);
    try {
      const result = await request<CollectionPreview>(
        path + "/collections/" + encodeURIComponent(search.collectionKey) + "/preview?recursive=" + String(recursive),
        { signal: controller.signal },
      );
      if (!controller.signal.aborted) setCollectionPreview(result);
    } catch (failure) {
      if (!controller.signal.aborted) setPreviewError(zoteroError(failure));
    } finally {
      if (previewRequest.current === controller) {
        previewRequest.current = null;
        setPreviewLoading(false);
      }
    }
  }

  function queuePdf() {
    const picked = attachments?.find((entry) => entry.key === attachment);
    if (!item || !picked || importing) return;
    setBatch((previous) => previous.some((entry) => entry.itemKey === item.key && entry.attachment.key === picked.key)
      ? previous
      : [...previous, { itemKey: item.key, title: item.title, attachment: picked, status: "pending" }]);
  }

  function markPreviewImported(itemKey: string, attachmentKey: string) {
    setCollectionPreview((previous) => {
      if (!previous) return previous;
      const items = previous.items.map((paper) => {
        if (paper.key !== itemKey) return paper;
        const attachments = paper.attachments.map((pdf) => pdf.key === attachmentKey
          ? { ...pdf, status: "imported" as const } : pdf);
        return { ...paper, attachments, status: attachments.every((pdf) => pdf.status === "imported") ? "imported" as const : paper.status };
      });
      return { ...previous, items };
    });
  }

  async function importBatch(entries = batch) {
    if (importRequest.current || previewRequest.current) return;
    const targets = entries.filter((entry) => entry.status === "pending" || entry.status === "failed");
    if (!targets.length) return;
    const controller = new AbortController();
    importRequest.current = controller;
    setImporting(true);
    setMessage("");
    setImportError("");
    let imported = 0;
    for (const { itemKey, attachment: entry } of targets) {
      if (controller.signal.aborted) return;
      const update = (status: BatchEntry["status"], error?: string) => {
        setBatch((previous) => previous.map((item) => item.itemKey === itemKey && item.attachment.key === entry.key
          ? { ...item, status, error } : item));
      };
      update("running");
      try {
        const result = await postImport(itemKey, entry.key, controller.signal);
        if (controller.signal.aborted) return;
        onImported(result.version);
        update("imported");
        markPreviewImported(itemKey, entry.key);
        imported += 1;
      } catch (failure) {
        if (controller.signal.aborted) return;
        update("failed", zoteroError(failure));
      }
    }
    setMessage("本批次已完成 " + imported + " / " + targets.length + " 项。");
    setImporting(false);
    importRequest.current = null;
  }

  async function importPdf(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!item || !attachment || importRequest.current || previewRequest.current) return;
    const controller = new AbortController();
    importRequest.current = controller;
    setImporting(true);
    setImportError("");
    setMessage("");
    try {
      const result = await postImport(item.key, attachment, controller.signal);
      if (controller.signal.aborted) return;
      onImported(result.version);
      markPreviewImported(item.key, attachment);
      setBatch((previous) => previous.map((entry) => entry.itemKey === item.key && entry.attachment.key === attachment
        ? { ...entry, status: "imported", error: undefined } : entry));
      setMessage((result.created ? "已从 Zotero 导入 · " : "已关联 Zotero 来源 · ") + result.version.title);
    } catch (failure) {
      if (!controller.signal.aborted) setImportError(zoteroError(failure));
    } finally {
      if (importRequest.current === controller) {
        importRequest.current = null;
        if (!controller.signal.aborted) setImporting(false);
      }
    }
  }

  const nextStart = page?.next_start;
  const previousStart = search.precedingStarts.at(-1);
  const collectionsByKey = new Map(collections.map((collection) => [collection.key, collection]));
  const batchByKey = new Map(batch.map((entry) => [entry.itemKey + "/" + entry.attachment.key, entry]));
  const previewTargets: BatchEntry[] = (collectionPreview?.items ?? []).flatMap((paper) =>
    paper.status === "ready" ? paper.attachments.filter((pdf) => pdf.status === "ready").map((pdf) => {
      const existing = batchByKey.get(paper.key + "/" + pdf.key);
      return {
        itemKey: paper.key, title: paper.title, attachment: pdf,
        status: existing?.status === "failed" ? "failed" : "pending",
        error: existing?.error,
      };
    }) : []);
  const previewCounts = collectionPreview?.items.reduce(
    (counts, paper) => ({ ...counts, [paper.status]: counts[paper.status] + 1 }),
    { ready: 0, imported: 0, missing_pdf: 0, unavailable: 0 },
  );
  function importCollection() {
    if (importRequest.current) return;
    const targetsByKey = new Map(previewTargets.map((entry) => [entry.itemKey + "/" + entry.attachment.key, entry]));
    setBatch((previous) => [
      ...previous.filter((entry) => !targetsByKey.has(entry.itemKey + "/" + entry.attachment.key)),
      ...previewTargets,
    ]);
    void importBatch(previewTargets);
  }
  const batchCount = batch.filter((entry) => entry.status !== "imported").length;
  const queuedAttachment = batch.some((entry) => entry.itemKey === item?.key && entry.attachment.key === attachment);
  const batchLabel = { pending: "待导入", running: "正在导入", imported: "已导入", failed: "导入失败" };

  return (
    <details className={library.tool} onToggle={(event) => { if (event.currentTarget.open) setOpened(true); }}>
      <summary className={library.toolSummary}>
        <LibraryBig size={17} aria-hidden="true" />
        <span>从 Zotero 导入</span>
        <ChevronDown size={15} aria-hidden="true" />
      </summary>
      {opened && (
        <div className={styles.stack + " " + library.zotero}>
          <form className={styles.stack} onSubmit={handleSearch}>
            <label>Zotero 文件夹
              <select value={search.collectionKey} disabled={importing} onChange={(event) => {
                changeSearch({ query: query.trim(), collectionKey: event.currentTarget.value, start: 0, precedingStarts: [] });
              }}>
                <option value="">整个 Zotero 库</option>
                {collections.map((collection) => (
                  <option key={collection.key} value={collection.key}>{collectionName(collection, collectionsByKey)}</option>
                ))}
              </select>
            </label>
            <label>标题或作者
              <input type="search" value={query} maxLength={250} placeholder="输入论文标题或作者"
                onChange={(event) => setQuery(event.currentTarget.value)} />
            </label>
            <button type="submit" disabled={loading || importing}>搜索 Zotero</button>
          </form>
          {importError && <p className={styles.error} role="alert">{importError}</p>}
          {message && <p className={library.importMessage} role="status">{message}</p>}
          {search.collectionKey && (
            <section className={styles.zoteroAttachment + " " + library.importSection} aria-label="Zotero 文件夹批量导入">
              <div className={styles.actions}>
                <label className={styles.inlineLabel}>
                  <input type="checkbox" checked={recursive} disabled={importing}
                    onChange={(event) => { setRecursive(event.currentTarget.checked); clearCollectionPreview(); }} />
                  包含子文件夹
                </label>
                <button type="button" disabled={importing || previewLoading} onClick={() => void loadCollectionPreview()}>
                  {previewLoading ? "正在预检文件夹…" : "预检文件夹"}
                </button>
              </div>
              {previewError && <p className={styles.error} role="alert">{previewError}</p>}
              {previewLoading && <p className={styles.help} role="status">正在检查文件夹下的论文和 PDF…</p>}
              {collectionPreview && previewCounts && (
                <>
                  <p className={styles.help} role="status">
                    {collectionPreview.collection_keys.length} 个文件夹 · {collectionPreview.items.length} 篇论文 · {previewTargets.length} 份 PDF 待导入
                    {previewCounts.imported > 0 && " · " + previewCounts.imported + " 篇已导入"}
                    {previewCounts.missing_pdf > 0 && " · " + previewCounts.missing_pdf + " 篇无 PDF"}
                    {previewCounts.unavailable > 0 && " · " + previewCounts.unavailable + " 篇无法读取"}
                  </p>
                  {collectionPreview.items.length > 0 && (
                    <details className={styles.collectionPreviewItems}>
                      <summary>查看预检清单</summary>
                      <ul className={styles.zoteroResults} aria-label="文件夹预检清单">
                        {collectionPreview.items.map((paper) => (
                          <li key={paper.key} className={styles.batchItem}>
                            <strong>{paper.title}</strong>
                            <span className={styles.help}>{previewStatus[paper.status]}
                              {paper.error && " · " + (zoteroErrors[paper.error.code] ?? paper.error.message)}
                            </span>
                            {paper.attachments.map((pdf) => <span className={styles.help} key={pdf.key}>
                              {pdf.filename || pdf.title || pdf.key} · {previewStatus[pdf.status]}
                            </span>)}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                  <button type="button" className={styles.primary} disabled={importing || !previewTargets.length} onClick={importCollection}>
                    导入 {previewTargets.length} 份文件夹 PDF
                  </button>
                </>
              )}
            </section>
          )}
          {loading && <p className={styles.help} role="status">正在读取 Zotero 条目…</p>}
          {searchError && (
            <div className={styles.stack}>
              <p className={styles.error} role="alert">{searchError}</p>
              <button type="button" disabled={loading || importing} onClick={() => {
                if (collectionError) setCollectionRetry((count) => count + 1);
                setSearch({ ...search });
              }}>重试当前页</button>
            </div>
          )}
          {collectionError && !searchError && !loading && (
            <div className={styles.stack}>
              <p className={styles.help}>文件夹暂不可用。{collectionError}</p>
              <button type="button" disabled={importing} onClick={() => setCollectionRetry((count) => count + 1)}>重新读取文件夹</button>
            </div>
          )}
          {page && (
            <>
              {!page.items.length && <p className={styles.help}>{nextStart != null
                ? "这一页没有可导入的文献条目。"
                : "没有匹配的 Zotero 条目。"}</p>}
              <ul className={styles.zoteroResults} aria-label="Zotero 条目">
                {page.items.map((entry) => {
                  const metadata = [entry.creators.join("、"), entry.year].filter(Boolean).join(" · ");
                  return (
                    <li key={entry.key}>
                      <button type="button" aria-pressed={item?.key === entry.key} disabled={importing}
                        onClick={() => chooseItem({ ...entry })}>
                        <strong>{entry.title}</strong>
                        {metadata && <span className={styles.help}>{metadata}</span>}
                      </button>
                    </li>
                  );
                })}
              </ul>
            </>
          )}
          {(previousStart != null || nextStart != null) && (
            <nav className={styles.actions} aria-label="Zotero 条目分页">
              {previousStart != null && <button type="button" disabled={loading || importing} onClick={() => changeSearch({
                ...search, start: previousStart, precedingStarts: search.precedingStarts.slice(0, -1),
              })}><ArrowLeft size={14} aria-hidden="true" />上一页</button>}
              {nextStart != null && <button type="button" disabled={loading || importing} onClick={() => changeSearch({
                ...search, start: nextStart, precedingStarts: [...search.precedingStarts, search.start],
              })}>下一页<ArrowRight size={14} aria-hidden="true" /></button>}
            </nav>
          )}
          {item && (
            <div className={styles.zoteroAttachment + " " + library.importSection}>
              <strong>{item.title}</strong>
              {loadingAttachments && <p className={styles.help} role="status">正在读取 PDF 附件…</p>}
              {attachmentError && <p className={styles.error} role="alert">{attachmentError}</p>}
              {!loadingAttachments && attachments?.length === 0 && <p className={styles.help}>此条目没有 PDF 附件。</p>}
              {!!attachments?.length && (
                <form className={styles.stack} onSubmit={importPdf}>
                  <label>PDF 附件
                    <select value={attachment} required disabled={importing} onChange={(event) => setAttachment(event.currentTarget.value)}>
                      {!attachment && <option value="">选择附件</option>}
                      {attachments.map((entry) => (
                        <option key={entry.key} value={entry.key}>{entry.title || entry.filename || entry.key}</option>
                      ))}
                    </select>
                  </label>
                  <div className={styles.actions}>
                    <button type="submit" disabled={!attachment || importing || previewLoading}>导入所选 PDF</button>
                    <button type="button" disabled={!attachment || importing || queuedAttachment} onClick={queuePdf}>
                      {queuedAttachment ? "已加入队列" : "加入批量导入"}
                    </button>
                  </div>
                </form>
              )}
            </div>
          )}
          {batch.length > 0 && (
            <section className={styles.zoteroAttachment + " " + library.importSection} aria-label="Zotero 批量导入">
              <h3>批量导入（{batchCount} 项待处理）</h3>
              <progress className={library.importProgress} aria-label="队列已导入项" value={batch.length - batchCount} max={batch.length} />
              <ul className={styles.zoteroResults}>
                {batch.map((entry) => (
                  <li key={entry.itemKey + "/" + entry.attachment.key} className={styles.batchItem}>
                    <strong>{entry.title}</strong>
                    <span className={styles.help}>{entry.attachment.filename || entry.attachment.title} · {batchLabel[entry.status]}</span>
                    {entry.error && <p className={styles.error} role="alert">{entry.error}</p>}
                    <button type="button" onClick={() => setBatch((previous) => previous.filter((item) => item !== entry))}
                      disabled={importing} aria-label={"移除 " + entry.title + " / " + entry.attachment.key}>移除</button>
                  </li>
                ))}
              </ul>
              <div className={styles.actions}>
                <button type="button" className={styles.primary} onClick={() => void importBatch()} disabled={importing || previewLoading || !batchCount}>
                  {importing ? "正在导入…" : "导入或重试队列"}
                </button>
                {batchCount < batch.length && (
                  <button type="button" disabled={importing} onClick={() => setBatch((previous) => previous.filter((entry) => entry.status !== "imported"))}>
                    清理已导入
                  </button>
                )}
              </div>
            </section>
          )}
        </div>
      )}
    </details>
  );
}
