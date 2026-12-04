import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ChevronDown, Upload } from "lucide-react";

import { ApiError, errorMessage, projectPath, request } from "./api";
import type { PaperImportPreview, PaperVersion } from "./api";
import library from "./paper-library.module.css";
import styles from "./workspace.module.css";

const outcomes = {
  new_paper: { title: "新论文", description: "将新增一篇论文并索引 PDF。", action: "导入新论文" },
  same_pdf: { title: "PDF 已存在", description: "将使用已有版本。", action: "使用已有版本" },
  new_version: { title: "已有论文的新版本", description: "将保留历史版本并索引新 PDF。", action: "导入新版本" },
  conflict: { title: "论文标识冲突", description: "请检查 PDF、BibTeX 条目或引用键后重新预检。", action: null },
} satisfies Record<PaperImportPreview["status"], { title: string; description: string; action: string | null }>;

const matchReasons: Record<string, string> = {
  sha256: "相同 PDF",
  doi: "DOI",
  arxiv: "arXiv ID",
  zotero: "Zotero 条目",
  identity: "论文标识",
};

export function PaperImport({ projectId, onImported }: { projectId: string; onImported: (version: PaperVersion) => void }) {
  const [busy, setBusy] = useState<"preview" | "commit" | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [hasBibtex, setHasBibtex] = useState(false);
  const [preview, setPreview] = useState<{ body: FormData; result: PaperImportPreview } | null>(null);
  const activeRequest = useRef<AbortController | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const path = projectPath(projectId) + "/imports";
  const outcome = preview && outcomes[preview.result.status];

  useEffect(() => () => activeRequest.current?.abort(), []);

  function invalidate() {
    activeRequest.current?.abort();
    activeRequest.current = null;
    setBusy(null);
    setPreview(null);
    setMessage("");
    setError("");
  }

  async function check(form: HTMLFormElement) {
    if (activeRequest.current) return;
    const body = new FormData(form);
    const bibtex = body.get("bibtex");
    if (!(bibtex instanceof File) || !bibtex.size) {
      body.delete("bibtex");
      body.delete("bibtex_key");
    } else if (!String(body.get("bibtex_key") ?? "").trim()) {
      body.delete("bibtex_key");
    }
    const controller = new AbortController();
    activeRequest.current = controller;
    setBusy("preview");
    setPreview(null);
    setMessage("");
    setError("");
    try {
      const result = await request<PaperImportPreview>(path + "/preview", { method: "POST", body, signal: controller.signal });
      if (!controller.signal.aborted) setPreview({ body, result });
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        setBusy(null);
      }
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void check(event.currentTarget);
  }

  async function commit() {
    if (activeRequest.current || !preview || preview.result.status === "conflict") return;
    const controller = new AbortController();
    activeRequest.current = controller;
    setBusy("commit");
    setError("");
    const body = new FormData();
    preview.body.forEach((value, key) => body.append(key, value));
    if (preview.result.preview_token) body.set("preview_token", preview.result.preview_token);
    try {
      const result = await request<{ version: PaperVersion; created: boolean }>(
        path, { method: "POST", body, signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      onImported(result.version);
      formRef.current?.reset();
      setHasBibtex(false);
      setPreview(null);
      setMessage((result.created ? "已导入 · " : "已使用已有版本 · ") + result.version.title);
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (failure instanceof ApiError && failure.status === 409) {
        setPreview(null);
        setError("导入匹配已变化。请重新预检后确认。");
      } else {
        setError(errorMessage(failure));
      }
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        setBusy(null);
      }
    }
  }

  return (
    <details className={library.tool}>
      <summary className={library.toolSummary}>
        <Upload size={17} aria-hidden="true" />
        <span>导入论文</span>
        <ChevronDown size={15} aria-hidden="true" />
      </summary>
      <form onSubmit={submit} onChange={invalidate} className={styles.stack + " " + library.pdfForm} ref={formRef}
        aria-label="手动导入论文" aria-busy={!!busy}>
        <label>PDF 文件<input name="pdf" type="file" accept="application/pdf,.pdf" required disabled={busy === "commit"} /></label>
        <label>BibTeX（可选）<input name="bibtex" type="file" accept=".bib" disabled={busy === "commit"}
          onChange={(event) => setHasBibtex(!!event.currentTarget.files?.length)} /></label>
        {hasBibtex && <label>BibTeX 引用键 <span className={styles.help}>包含多篇时填写</span>
          <input name="bibtex_key" maxLength={300} disabled={busy === "commit"} /></label>}
        {!preview && <button type="submit" disabled={!!busy}>{busy === "preview" ? "正在预检 PDF…" : "预检导入"}</button>}
      </form>
      {preview && outcome && (
        <div className={styles.importPreview} data-conflict={preview.result.status === "conflict"}>
          <div role="status" aria-atomic="true">
            <strong>{outcome.title}</strong>
            <p>{preview.result.title}</p>
            <p className={styles.help}>{outcome.description}</p>
            {preview.result.matches.length > 0 && (
              <ul aria-label="匹配论文">
                {preview.result.matches.map((match) => (
                  <li key={match.paper_id}>
                    {match.title}
                    <span className={styles.help}> · {match.reasons.map((reason) => matchReasons[reason] ?? reason).join("、")}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {outcome.action && <button type="button" className={styles.primary} disabled={!!busy}
            onClick={() => void commit()}>{busy === "commit" ? "正在确认导入…" : outcome.action}</button>}
          <button type="button" className={styles.textButton} disabled={!!busy}
            onClick={() => { if (formRef.current) void check(formRef.current); }}>重新预检</button>
        </div>
      )}
      {message && <p className={styles.statusText} role="status">{message}</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
    </details>
  );
}
