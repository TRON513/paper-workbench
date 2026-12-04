import { useEffect, useId, useRef } from "react";
import type { MouseEvent } from "react";

import { fieldLabels, skills } from "./api";
import type { Evidence, FieldId, Report, ResearchBrief as ResearchBriefData } from "./api";
import { PdfLink } from "./pdf-link";
import styles from "./workspace.module.css";

const roles: Record<string, string> = {
  collect: "原文取证",
  compare: "跨论文综合",
  extract: "原文取证",
  collector: "原文取证",
  retrieval: "原文取证",
  evidence: "原文取证",
  synthesis: "跨论文综合",
  synthesizer: "跨论文综合",
  audit: "引文审计",
  auditor: "引文审计",
  citation_audit: "引文审计",
  evidence_auditor: "引文审计",
  reviser: "复核修订",
  finalizer: "整理报告",
  review: "人工复核",
  narrative_writer: "综述撰写",
};

const statuses: Record<string, string> = {
  completed: "完成",
  pending: "待执行",
  running: "执行中",
  offline: "离线规则",
  fallback: "回退",
  insufficient_evidence: "证据不足",
  skipped: "已跳过",
  passed: "通过",
  failed: "失败",
  verified: "已校验",
  partial: "部分完成",
  generated: "已生成",
  unavailable: "未生成",
};

type Source = Evidence & { title: string; number: number };
type BriefItem = ResearchBriefData["sections"][number]["items"][number];

const synthesisLabels = {
  complete: "各批次均有经核验的模型归纳",
  partial: "部分综合 · 其余为原文摘录",
  evidence_only: "仅原文证据",
};

export function ResearchBrief({ projectId, brief, papers, anchorPrefix, onRegenerate }: {
  projectId: string;
  brief: ResearchBriefData;
  papers: Report["papers"];
  anchorPrefix?: string;
  onRegenerate?: () => void;
}) {
  const fallbackId = useId();
  const briefId = anchorPrefix ?? fallbackId;
  const appendixRef = useRef<HTMLDetailsElement>(null);
  const narrativeSections = brief.narrative?.sections.filter((section) => section.paragraphs.length > 0) ?? [];
  const isSurvey = brief.kind === "field_survey";
  const hasNarrativeReport = isSurvey && !!brief.narrative;
  const availableEvidence = new Map<string, Evidence & { title: string }>();
  for (const paper of papers) {
    for (const field of Object.values(paper.fields)) {
      if (field && field.status !== "missing") {
        availableEvidence.set(field.evidence.id, { ...field.evidence, title: paper.version.title });
      }
    }
  }

  const sources = new Map<string, Source>();
  const statements = [
    ...narrativeSections.flatMap((section) => section.paragraphs),
    ...brief.sections.flatMap((section) => section.items),
  ];
  for (const statement of statements) {
    for (const id of statement.evidence_ids) {
      const citation = availableEvidence.get(id);
      if (citation && !sources.has(id)) {
        sources.set(id, { ...citation, number: sources.size + 1 });
      }
    }
  }
  const citedVersions = new Set(Array.from(sources.values(), (source) => source.version_id));
  const sections = brief.sections.filter((section) => section.items.length > 0);
  const allExtracts = sections.length > 0 && sections.every((section) => section.items.every((item) => item.origin === "extractive"));
  const synthesis = brief.synthesis_status ?? (allExtracts ? "evidence_only" : undefined);
  const proseNotice = isSurvey && (
    !brief.narrative ? "这份历史综述包含证据附录。使用相同论文重新运行可生成正文。"
      : brief.narrative.status === "partial" ? "部分章节已生成，证据与参考摘录可在附录中查阅。"
      : brief.narrative.status === "offline" ? "离线运行保留了证据附录。选择模型运行可生成正文。"
      : brief.narrative.status === "unavailable" ? "本次运行未生成可用的正文。可查看证据附录或重新运行。"
      : null
  );

  useEffect(() => {
    const target = document.getElementById(window.location.hash.slice(1));
    if (target && appendixRef.current?.contains(target)) {
      appendixRef.current.open = true;
      target.scrollIntoView?.({ block: "start" });
    }
  }, [briefId]);

  function openAppendixLink(event: MouseEvent<HTMLAnchorElement>) {
    if (appendixRef.current && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      appendixRef.current.open = true;
    }
  }

  function citationLinks(evidenceIds: string[]) {
    const citations = [...new Set(evidenceIds)].flatMap((id) => sources.get(id) ?? []);
    return citations.map(({ id, number }) => (
      <a href={"#" + briefId + "-source-" + number} key={id} className={styles.citeLink}
        onClick={openAppendixLink} aria-label={"定位到报告证据 " + number}>[{number}]</a>
    ));
  }

  function itemContent(item: BriefItem) {
    return (
      <>
        {item.label && <strong className={styles.briefItemLabel}>{item.label}</strong>}
        <p className={styles.briefItemText}>{item.text}</p>
        {item.evidence_ids.length > 0 && <div className={styles.briefCitations} aria-label="本段引用">
          {citationLinks(item.evidence_ids)}
        </div>}
      </>
    );
  }

  return (
    <section className={styles.researchBrief} aria-labelledby={briefId + "-title"}>
      <header className={styles.briefLead}>
        <h3 id={briefId + "-title"}>{skills[brief.kind]}报告</h3>
      </header>
      {proseNotice && <div className={styles.actions}>
        <p className={styles.help}>{proseNotice}</p>
        {onRegenerate && !narrativeSections.length && (
          <button type="button" className={styles.textButton} onClick={onRegenerate}>用相同论文重新生成</button>
        )}
      </div>}
      <nav className={styles.briefNavigation} aria-label="报告目录">
        {narrativeSections.map((section) => <a key={section.kind}
          href={"#" + briefId + "-narrative-" + section.kind}>{section.title}</a>)}
        {narrativeSections.length === 0 && sections.map((section, index) => <a key={section.kind + "/" + index} onClick={openAppendixLink}
          href={"#" + briefId + "-section-" + index}>{section.title}</a>)}
        {brief.gaps.length > 0 && <a href={"#" + briefId + "-gaps"} onClick={openAppendixLink}>取证缺口</a>}
        {sources.size > 0 && <a href={"#" + briefId + "-sources"} onClick={openAppendixLink}>报告引用</a>}
        {papers.length > 0 && <a href={"#" + briefId + "-papers"} onClick={openAppendixLink}>逐篇证据目录</a>}
      </nav>
      {narrativeSections.length > 0 && (
        <article className={styles.briefNarrative} aria-label="综述正文">
          {narrativeSections.map((section) => {
            const headingId = briefId + "-narrative-" + section.kind;
            return (
              <section key={section.kind} aria-labelledby={headingId}>
                <h4 id={headingId}>{section.title}</h4>
                {section.paragraphs.map((paragraph, index) => (
                  <p key={index} className={styles.briefItemText}>
                    {paragraph.text}{" "}<span className={styles.narrativeCitations}>{citationLinks(paragraph.evidence_ids)}</span>
                  </p>
                ))}
              </section>
            );
          })}
        </article>
      )}
      <details className={styles.briefAppendix} ref={appendixRef} open={!isSurvey || !brief.narrative}>
        <summary>证据附录</summary>
        <div className={styles.briefAppendixContent}>
          <div className={styles.briefLead}>
            <div>
              {!hasNarrativeReport && synthesis && <p className={styles.synthesisState} data-status={synthesis}>{synthesisLabels[synthesis]}</p>}
              <p>{brief.coverage.with_evidence} / {brief.coverage.total} 篇论文有可用证据
                {!hasNarrativeReport && brief.synthesis_batches &&
                  " · " + brief.synthesis_batches.with_synthesis + " / " + brief.synthesis_batches.total + " 批生成综合"}
              </p>
              {brief.evidence_coverage && (
                <p>方法证据覆盖 {brief.evidence_coverage.with_method} 篇 · 报告引用 {brief.evidence_coverage.represented} 篇
                  {!hasNarrativeReport && " · 综合引用 " + brief.evidence_coverage.synthesized + " 篇"}
                </p>
              )}
            </div>
            {brief.stages.length > 0 && <details className={styles.briefProcess}>
              <summary>运行过程</summary>
              <ul className={styles.briefStages} aria-label="报告阶段">
                {brief.stages.map((stage, index) => (
                  <li key={stage.role + "/" + index} data-status={stage.status}>
                    {roles[stage.role] ?? stage.role} <span>{statuses[stage.status] ?? stage.status}</span>
                  </li>
                ))}
              </ul>
            </details>}
          </div>
          <div className={styles.briefSections}>
            {sections.map((section, index) => {
              const mainItems = section.items.filter((item) => item.origin !== "extractive");
              const extracts = section.items.filter((item) => item.origin === "extractive");
              const headingId = briefId + "-section-" + index;
              return (
                <section key={section.kind + "/" + index} aria-labelledby={headingId}>
                  <h4 id={headingId}>{section.title}</h4>
                  {mainItems.map((item, itemIndex) =>
                    <article className={styles.briefParagraph} key={itemIndex}>{itemContent(item)}</article>)}
                  {extracts.length > 0 && (
                    <details className={styles.briefExtracts} open={mainItems.length === 0 && extracts.length <= 3}>
                      <summary>原文摘录（{extracts.length} 条）</summary>
                      <ul>{extracts.map((item, itemIndex) => <li key={itemIndex}>{itemContent(item)}</li>)}</ul>
                    </details>
                  )}
                </section>
              );
            })}
            {!sections.length && <p className={styles.help}>本报告暂无可呈现的结论或摘录。</p>}
          </div>
          {brief.gaps.length > 0 && (
            <section className={styles.briefGaps} aria-labelledby={briefId + "-gaps"}>
              <h4 id={briefId + "-gaps"}>取证缺口</h4>
              <ul>{brief.gaps.map((gap, index) => <li key={index}>{gap}</li>)}</ul>
            </section>
          )}
          {sources.size > 0 && (
            <section className={styles.briefSources} aria-labelledby={briefId + "-sources"}>
              <h4 id={briefId + "-sources"}>报告引用</h4>
              <ol className={styles.sources} aria-label="报告原文引用">
                {Array.from(sources.values(), (source) => (
                  <li id={briefId + "-source-" + source.number} key={source.id} tabIndex={-1}>
                    <div className={styles.sectionTop}>
                      <strong>[{source.number}] {source.title}</strong>
                      <PdfLink projectId={projectId} versionId={source.version_id} title={source.title} page={source.page}>PDF 第 {source.page} 页 ↗</PdfLink>
                    </div>
                    <blockquote className={styles.quote}>{source.quote}</blockquote>
                  </li>
                ))}
              </ol>
            </section>
          )}
          {papers.length > 0 && (
            <section className={styles.briefPaperDirectory} aria-labelledby={briefId + "-papers"}>
              <h4 id={briefId + "-papers"}>逐篇证据目录（{papers.length} 篇）</h4>
              <ul>
                {papers.map((paper) => {
                  const fields = (Object.entries(paper.fields) as [FieldId, Report["papers"][number]["fields"][FieldId]][])
                    .flatMap(([field, entry]) => entry && entry.status !== "missing" ? [{ field, entry }] : []);
                  return (
                    <li key={paper.version.id}>
                      <details>
                        <summary>
                          <span>{paper.version.title}</span>
                          <small>{fields.length ? fields.length + " 项证据" : "无可用证据"}
                            {citedVersions.has(paper.version.id) && " · 报告引用"}
                          </small>
                        </summary>
                        <PdfLink projectId={projectId} versionId={paper.version.id} title={paper.version.title}>打开整篇 PDF ↗</PdfLink>
                        <dl>
                          {fields.map(({ field, entry }) => (
                            <div key={field}>
                              <div className={styles.sectionTop}>
                                <dt>{fieldLabels[field] ?? field}</dt>
                                <PdfLink projectId={projectId} versionId={paper.version.id} title={paper.version.title} page={entry.evidence.page}>
                                  PDF 第 {entry.evidence.page} 页 ↗
                                </PdfLink>
                              </div>
                              <dd>
                                {entry.value !== entry.evidence.quote && <p>{entry.value}</p>}
                                <blockquote className={styles.quote}>{entry.evidence.quote}</blockquote>
                              </dd>
                            </div>
                          ))}
                        </dl>
                      </details>
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
        </div>
      </details>
    </section>
  );
}
