import { fieldLabels } from "./api";
import type { Report, VerificationSummary as Verification } from "./api";
import styles from "./workspace.module.css";

const issueLabels: Record<string, string> = {
  field_malformed: "字段引用格式不完整",
  field_wrong_source: "字段引用与论文版本不符",
  field_proof_mismatch: "字段摘录与 PDF 原文不一致",
  claim_malformed: "研究条目的引文格式不完整",
  claim_dangling_citation: "研究条目包含无法定位的引用",
  claim_source_mismatch: "研究条目的来源与引用不符",
  claim_group_incomplete: "引用未覆盖所比较的论文",
  narrative_dangling_citation: "正文段落包含无法定位的引用",
};

export function VerificationSummary({ verification, papers, sections }: {
  verification: Verification;
  papers: Report["papers"];
  sections?: Array<{ kind: string; title: string }>;
}) {
  const titles = new Map(papers.map((paper) => [paper.version.id, paper.version.title]));
  const sectionTitles = new Map(sections?.map((section) => [section.kind, section.title]));
  const { pdfs_checked, pages_checked, fields_checked, fields_rejected, claims_checked, claims_rejected, issues } = verification;
  return (
    <section className={styles.verifierSummary} aria-label="草稿发布前的 PDF 引用校验" data-status={verification.status}>
      <h4>草稿发布前的 PDF 引用校验</h4>
      <p className={styles.help}>
        检查 {fields_checked} 个证据字段、{claims_checked} 个研究条目
        {verification.status === "partial" ? " · 排除 " + fields_rejected + " 个字段、" + claims_rejected + " 个条目" : " · 无排除项"}
      </p>
      {pdfs_checked !== undefined && pages_checked !== undefined && (
        <p className={styles.help}>核验 {pdfs_checked} 份 PDF、{pages_checked} 个引用页。</p>
      )}
      {verification.semantic_review_required && <p className={styles.help}>请结合原文复核研究解读。</p>}
      {issues.length > 0 && (
        <details>
          <summary>排除详情（{issues.length}）</summary>
          <ul>
            {issues.map((issue, index) => {
              const title = issue.version_id && titles.get(issue.version_id);
              const field = issue.field_id && fieldLabels[issue.field_id];
              const section = issue.section && sectionTitles.get(issue.section);
              return (
                <li key={index}>
                  {[title, field, section, issueLabels[issue.code] ?? "引用校验未通过"].filter(Boolean).join(" · ")}
                </li>
              );
            })}
          </ul>
        </details>
      )}
    </section>
  );
}
