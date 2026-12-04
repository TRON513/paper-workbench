"use client";

import { ChevronLeft, ChevronRight, Download, ExternalLink, Minus, Plus, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask, TextLayer } from "pdfjs-dist";

import { apiBase, versionPath } from "./api";
import styles from "./pdf-reader.module.css";

type Props = {
  projectId: string;
  versionId: string;
  title: string;
  page?: number;
  requestKey?: number;
  onClose: () => void;
};

type LoadedPdf = {
  url: string;
  document: PDFDocumentProxy;
  pdfjs: typeof import("pdfjs-dist");
};

const minZoom = 75;
const maxZoom = 250;
const assetPath = "/_pdfjs/";

function pageInRange(page: number, total: number) {
  return Number.isSafeInteger(page) ? Math.max(1, Math.min(page, total)) : 1;
}

export function PdfReader({ projectId, versionId, title, page = 1, requestKey, onClose }: Props) {
  const url = apiBase() + versionPath(projectId, versionId) + "/pdf";
  const [pdf, setPdf] = useState<LoadedPdf>();
  const [loadError, setLoadError] = useState("");
  const [pageError, setPageError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [pageNumber, setPageNumber] = useState(page);
  const [pageInput, setPageInput] = useState(String(page));
  const [zoom, setZoom] = useState(100);
  const [width, setWidth] = useState(0);
  const [drawing, setDrawing] = useState(true);
  const [downloadState, setDownloadState] = useState<{ file: LoadedPdf; status: "active" | "error" }>();
  const viewportRef = useRef<HTMLDivElement>(null);
  const sheetRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const textRef = useRef<HTMLDivElement>(null);
  const current = pdf?.url === url ? pdf : undefined;
  const total = current?.document.numPages ?? 0;
  const activePage = pageInRange(pageNumber, total || Number.MAX_SAFE_INTEGER);
  const downloadStatus = downloadState?.file === current ? downloadState?.status : undefined;

  useEffect(() => {
    const initial = pageInRange(page, total || Number.MAX_SAFE_INTEGER);
    setPageNumber(initial);
    setPageInput(String(initial));
    viewportRef.current?.scrollTo({ top: 0, left: 0 });
  }, [page, requestKey, total, url]);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const update = () => setWidth(Math.max(1, viewport.clientWidth - 32));
    update();
    const observer = new ResizeObserver(update);
    observer.observe(viewport);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    let disposed = false;
    let loading: PDFDocumentLoadingTask | undefined;
    setPdf(undefined);
    setLoadError("");
    async function load() {
      try {
        const pdfjs = await import("pdfjs-dist");
        if (disposed) return;
        pdfjs.GlobalWorkerOptions.workerSrc = new URL(
          "pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url,
        ).href;
        loading = pdfjs.getDocument({
          url,
          cMapUrl: assetPath + "cmaps/",
          standardFontDataUrl: assetPath + "standard_fonts/",
          iccUrl: assetPath + "iccs/",
          wasmUrl: assetPath + "wasm/",
        });
        const document = await loading.promise;
        if (!disposed) setPdf({ url, document, pdfjs });
      } catch (error) {
        if (disposed) return;
        const name = error instanceof Error ? error.name : "";
        setLoadError(name === "PasswordException" ? "此 PDF 需要密码，可在新标签页解锁。"
          : name === "InvalidPDFException" ? "此文件无法解析为 PDF。"
            : "无法加载此 PDF。请检查工作台服务和文件是否可用。");
      }
    }
    void load();
    return () => {
      disposed = true;
      void loading?.destroy().catch(() => {});
    };
  }, [attempt, url]);

  useEffect(() => {
    if (!current || !width || !sheetRef.current || !canvasRef.current || !textRef.current) return;
    const sheet = sheetRef.current;
    const canvas = canvasRef.current;
    const text = textRef.current;
    let disposed = false;
    let painting: RenderTask | undefined;
    let textLayer: TextLayer | undefined;
    setDrawing(true);
    setPageError("");
    text.replaceChildren();

    async function renderPage(source: LoadedPdf) {
      try {
        const original = await source.document.getPage(activePage);
        if (disposed) return;
        const natural = original.getViewport({ scale: 1 });
        const scale = width / natural.width * zoom / 100;
        const viewport = original.getViewport({ scale });
        const resolution = Math.min(window.devicePixelRatio || 1, 2, 4096 / Math.max(viewport.width, viewport.height));
        sheet.style.width = viewport.width + "px";
        sheet.style.height = viewport.height + "px";
        sheet.style.setProperty("--pdf-scale", String(scale * viewport.userUnit));
        canvas.width = Math.ceil(viewport.width * resolution);
        canvas.height = Math.ceil(viewport.height * resolution);
        painting = original.render({ canvas, viewport,
          transform: [resolution, 0, 0, resolution, 0, 0],
          annotationMode: source.pdfjs.AnnotationMode.DISABLE });
        textLayer = new source.pdfjs.TextLayer({
          textContentSource: original.streamTextContent({ includeMarkedContent: true }),
          container: text,
          viewport,
        });
        await Promise.all([painting.promise, textLayer.render()]);
      } catch {
        if (!disposed) setPageError("此页无法完整显示。可以重试或在新标签页打开原件。");
      } finally {
        if (!disposed) setDrawing(false);
      }
    }
    void renderPage(current);
    return () => {
      disposed = true;
      painting?.cancel();
      textLayer?.cancel();
    };
  }, [activePage, current, width, zoom]);

  function goToPage(value: number) {
    const next = Number.isSafeInteger(value) ? pageInRange(value, total) : activePage;
    setPageNumber(next);
    setPageInput(String(next));
    if (next !== activePage) viewportRef.current?.scrollTo({ top: 0, left: 0 });
  }

  async function download() {
    if (!current) return;
    const pending = { file: current, status: "active" } as const;
    setDownloadState(pending);
    try {
      const bytes = await current.document.getData();
      const href = URL.createObjectURL(new Blob([bytes], { type: "application/pdf" }));
      const anchor = document.createElement("a");
      anchor.href = href;
      anchor.download = (title.replace(/[\\/:*?"<>|]/g, "_").trim().slice(0, 110) || "论文") + ".pdf";
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
      setDownloadState((previous) => previous === pending ? undefined : previous);
    } catch {
      setDownloadState((previous) => previous === pending ? { file: current, status: "error" } : previous);
    }
  }

  return <aside className={styles.reader} aria-label="PDF 阅读器">
    <header className={styles.header}>
      <div className={styles.documentTitle}><span>PDF 原文</span><h2 title={title}>{title}</h2></div>
      <div className={styles.tools}>
        <a href={url + "#page=" + activePage} target="_blank" rel="noopener noreferrer"
          aria-label="在新标签页打开 PDF" title="在新标签页打开 PDF"><ExternalLink size={17} aria-hidden="true" /></a>
        <button type="button" onClick={() => void download()} disabled={!total || downloadStatus === "active"}
          aria-label="下载 PDF" title="下载 PDF"><Download size={17} aria-hidden="true" /></button>
        <button type="button" onClick={onClose} aria-label="关闭 PDF 阅读器" title="关闭 PDF 阅读器"><X size={19} aria-hidden="true" /></button>
      </div>
    </header>
    <div className={styles.toolbar} aria-label="PDF 操作">
      <form className={styles.tools} onSubmit={(event) => {
        event.preventDefault();
        if (total) goToPage(pageInput.trim() ? Number(pageInput) : activePage);
      }}>
        <button type="button" onClick={() => goToPage(activePage - 1)} disabled={!total || activePage <= 1}
          aria-label="PDF 上一页" title="上一页"><ChevronLeft size={17} aria-hidden="true" /></button>
        <input aria-label="PDF 页码" inputMode="numeric" value={pageInput} disabled={!total}
          size={3} onChange={(event) => setPageInput(event.currentTarget.value)} />
        <span className={styles.pageCount} aria-label={total ? "总页数 " + total : undefined}>/ {total || "—"}</span>
        <button type="button" onClick={() => goToPage(activePage + 1)} disabled={!total || activePage >= total}
          aria-label="PDF 下一页" title="下一页"><ChevronRight size={17} aria-hidden="true" /></button>
      </form>
      <div className={styles.tools}>
        <button type="button" onClick={() => setZoom((previous) => Math.max(minZoom, previous - 25))}
          disabled={!total || zoom <= minZoom} aria-label="缩小 PDF" title="缩小"><Minus size={16} aria-hidden="true" /></button>
        <button type="button" onClick={() => { setZoom(100); viewportRef.current?.scrollTo({ left: 0 }); }}
          disabled={!total} aria-label="PDF 适应宽度" title="适应宽度">{zoom}%</button>
        <button type="button" onClick={() => setZoom((previous) => Math.min(maxZoom, previous + 25))}
          disabled={!total || zoom >= maxZoom} aria-label="放大 PDF" title="放大"><Plus size={16} aria-hidden="true" /></button>
      </div>
    </div>
    {downloadStatus === "error" && <p className={styles.downloadError} role="alert">下载失败。可在新标签页打开原件后保存。</p>}
    <div className={styles.viewport} ref={viewportRef} tabIndex={0} role="region" aria-label={"PDF 第 " + activePage + " 页"}>
      {!current && !loadError && <p className={styles.notice} role="status">正在载入 PDF…</p>}
      {current && drawing && <p className={styles.notice} role="status">正在绘制第 {activePage} 页…</p>}
      {(loadError || pageError) && <div className={styles.notice}>
        <p role="alert">{loadError || pageError}</p>
        <button type="button" onClick={() => setAttempt((previous) => previous + 1)}>重新载入</button>
      </div>}
      {current && <div ref={sheetRef} className={styles.sheet} data-drawing={drawing || !!pageError}>
        <canvas ref={canvasRef} aria-hidden="true" />
        <div ref={textRef} className={styles.textLayer} />
      </div>}
    </div>
  </aside>;
}
