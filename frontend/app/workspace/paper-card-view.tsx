import { useEffect, useState } from "react";

import { errorMessage, fieldLabels, request } from "./api";
import { PdfLink, PdfPathLink } from "./pdf-link";
import readerStyles from "./paper-card-view.module.css";
import styles from "./workspace.module.css";

export type PaperCard = {
  id: string;
  version_id: string;
  paper_id: string;
  title: string;
  authors?: string[];
  year?: number | null;
  venue?: string | null;
  status: string;
  extraction_outdated?: boolean;
  fields: Array<{
    field: string;
    text: string;
    status: string;
    evidence: Array<{ page: number; quote: string; pdf_path: string }>;
  }>;
  topics: string[];
  scanned_pages: number;
  model_pages: number[];
};

const fieldNames: Record<string, string> = {
  ...fieldLabels,
  problem: "研究问题",
  motivation: "研究动机",
  insight: "核心思路",
  contribution: "主要贡献",
  contributions: "主要贡献",
  experimental_measurement: "实验结果",
  experimental_setup: "实验设置",
  experiments: "实验设置",
  experiment: "实验设置",
  results: "主要结果",
  ablation: "消融实验",
  reproducibility: "复现线索",
  source_excerpt: "相关原文",
  writing_exemplar: "写作范例",
};

const overviewSection = { id: "overview", label: "一句话速读", fields: ["overview"] };
const readingOrder = [
  overviewSection,
  { id: "motivation", label: "研究动机", fields: ["problem", "research_question", "motivation"] },
  { id: "method", label: "方法详解", fields: ["method", "insight"] },
  {
    id: "experiments", label: "实验关键结果",
    fields: ["experimental_setup", "experiments", "experiment", "dataset", "experimental_measurement", "results", "result", "ablation"],
  },
  { id: "contribution", label: "亮点与洞察", fields: ["contribution", "contributions"] },
  { id: "limits", label: "局限与复现", fields: ["limitations", "reproducibility", "resources"] },
];

export function cardStatus(status: string) {
  return status === "generated" ? "模型整理" : status === "evidence_only" ? "原文取证" : status;
}

export function PaperCardView({
  base, projectId, cardId, close, reanalyze, reanalyzing = false,
}: {
  base: string;
  projectId: string;
  cardId: string;
  close: () => void;
  reanalyze?: (versionId: string, title: string) => void;
  reanalyzing?: boolean;
}) {
  const [card, setCard] = useState<PaperCard>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const metadata = [card?.authors?.join("、"), card?.venue, card?.year].filter(Boolean).join(" · ");
  const sections = readingSections(card?.fields ?? []);
  const overview = sections.find(({ id }) => id === overviewSection.id);
  const chapterId = (id: string) => "paper-card-" + id;

  useEffect(() => {
    const controller = new AbortController();
    request<PaperCard>(base + "/" + encodeURIComponent(cardId), { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setCard(result);
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(errorMessage(failure));
      });
    return () => controller.abort();
  }, [attempt, base, cardId]);

  return (
    <section className={readerStyles.card} aria-labelledby="deep-card-title" tabIndex={-1} id="deep-card">
      <div className={`${styles.sectionTop} ${readerStyles.titleRow}`}>
        <h3 id="deep-card-title">{card?.title ?? "论文卡详情"}</h3>
        <button type="button" className={styles.textButton} onClick={close}>关闭卡片</button>
      </div>
      {error && <div className={styles.actions}>
        <p className={styles.error} role="alert">{error}</p>
        <button type="button" onClick={() => { setError(""); setAttempt((value) => value + 1); }}>重试加载卡片</button>
      </div>}
      {!card && !error && <p className={styles.help} role="status">正在加载论文卡…</p>}
      {card && (
        <>
          {metadata && <p className={styles.help}>{metadata}</p>}
          <div className={styles.runFacts}>
            <span className={styles.pill}>{cardStatus(card.status)}</span>
            <span>扫描 {card.scanned_pages} 页 · 模型处理 {card.model_pages.length} 页</span>
            <PdfLink projectId={projectId} versionId={card.version_id} title={card.title}>打开 PDF</PdfLink>
            {reanalyze && <button type="button" disabled={reanalyzing} onClick={() => reanalyze(card.version_id, card.title)}>
              {reanalyzing ? "分析中…" : card.status === "generated" ? "重新分析" : "用模型分析"}
            </button>}
          </div>
          {card.status === "evidence_only" && <p className={styles.help}>当前卡片仅有原文证据。展开各节查看对应 PDF 页。</p>}
          {card.extraction_outdated && <p className={styles.help} role="status">这张历史卡片使用了旧版 PDF 文本。重新分析可使用修复后的文本。</p>}
          {card.topics.length > 0 && <ul className={styles.deepTags} aria-label="卡片主题">
            {card.topics.map((topic) => <li className={styles.pill} key={topic}>{topic}</li>)}
          </ul>}
          {overview && (
            <section className={readerStyles.lead} id={chapterId(overview.id)} aria-label={overview.label} tabIndex={-1}>
              <h4>{overview.label}</h4>
              <CardField fields={overview.fields} projectId={projectId} title={card.title} />
            </section>
          )}
          {sections.length > 1 && (
            <nav className={readerStyles.contents} aria-label="论文卡目录">
              {sections.map(({ id, label }) => <a key={id} href={"#" + chapterId(id)}>{label}</a>)}
            </nav>
          )}
          {sections.length === 0 && <p className={styles.help}>当前卡片暂无可定位的字段。</p>}
          {sections.filter(({ id }) => id !== overviewSection.id).map(({ id, label, fields }) => (
            <section className={readerStyles.chapter} key={id} id={chapterId(id)} aria-label={label} tabIndex={-1}>
              <h4>{label}</h4>
              {fieldGroups(fields).map(([name, entries], _, groups) => (
                <CardField key={name}
                  label={groups.length > 1 || id === "experiments" || id === "supplement" ? name : undefined}
                  fields={entries} projectId={projectId} title={card.title}
                />
              ))}
            </section>
          ))}
        </>
      )}
    </section>
  );
}

function readingSections(fields: PaperCard["fields"]) {
  const unassigned = new Set(fields);
  const sections = readingOrder.flatMap((section) => {
    const entries = section.fields.flatMap((name) => fields.filter((field) => field.field === name));
    for (const entry of entries) unassigned.delete(entry);
    return entries.length ? [{ id: section.id, label: section.label, fields: entries }] : [];
  });
  if (unassigned.size) sections.push({ id: "supplement", label: "补充材料", fields: [...unassigned] });
  return sections;
}

function fieldGroups(fields: PaperCard["fields"]) {
  const groups = new Map<string, PaperCard["fields"]>();
  for (const field of fields) {
    const label = fieldNames[field.field] ?? field.field;
    const entries = groups.get(label) ?? [];
    entries.push(field);
    groups.set(label, entries);
  }
  return [...groups];
}

function CardField({ label, fields, projectId, title }: {
  label?: string; fields: PaperCard["fields"]; projectId: string; title: string;
}) {
  const paragraphs = new Set<string>();
  type Source = PaperCard["fields"][number]["evidence"][number];
  const evidence = new Map<string, { source: Source; needsReview: boolean }>();
  const quotes = new Set<string>();
  for (const field of fields) {
    if (field.status === "model_draft" && field.text.trim()) paragraphs.add(field.text.trim());
    for (const source of field.evidence) {
      const quote = source.quote.replace(/\s+/g, " ").trim();
      quotes.add(quote);
      const key = source.pdf_path + "\n" + quote;
      const previous = evidence.get(key);
      if (!previous || field.status === "needs_review") {
        evidence.set(key, { source, needsReview: field.status === "needs_review" });
      }
    }
  }
  const prose = [...paragraphs].filter((paragraph) => !quotes.has(paragraph.replace(/\s+/g, " ")));
  return (
    <div className={readerStyles.field}>
      {label && <h5>{label}</h5>}
      {prose.map((body) => <p key={body}>{body}</p>)}
      {evidence.size > 0 && <details className={readerStyles.evidence}>
        <summary>原文证据（{evidence.size}）</summary>
        <ul className={styles.deepFieldSources}>
          {[...evidence].map(([id, { source, needsReview }]) => (
            <li key={id}>
              <blockquote className={styles.quote}>{source.quote}</blockquote>
              <PdfPathLink path={source.pdf_path} projectId={projectId} title={title}>PDF 第 {source.page} 页</PdfPathLink>
              {needsReview && <small className={styles.help}> · 排版待核</small>}
            </li>
          ))}
        </ul>
      </details>}
      {evidence.size === 0 && prose.length === 0 && <p className={styles.help}>暂无可定位的原文证据。</p>}
    </div>
  );
}
