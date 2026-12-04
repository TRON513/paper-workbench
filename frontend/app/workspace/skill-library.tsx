import { skills } from "./api";
import type { Skill } from "./api";
import { ArrowRight, skillIcons } from "./workbench-icons";
import styles from "./workspace.module.css";

export type LaunchSkill = Exclude<Skill, "vlm_token_pruning">;
export type Workflow = LaunchSkill | "rag";
export type Scope = "selected" | "latest";

export const skillConfiguration: Record<LaunchSkill, {
  min: number;
  max: number;
  question: string;
  action: string;
  description: string;
  icon: string;
  requireQuestion?: boolean;
}> = {
  paper_discussion: {
    min: 2,
    max: 12,
    question: "围绕这个主题，论文之间有哪些共识、分歧和可进一步验证的问题？",
    action: "开始讨论",
    description: "比较多篇论文的方法、实验设置和结论，梳理共识与分歧。",
    icon: "discussion",
  },
  field_survey: {
    min: 1,
    max: 64,
    question: "这些论文呈现了哪些研究主线、证据空白和可优先跟进的问题？",
    action: "生成综述",
    description: "从项目文献中整理研究主线、证据覆盖和下一步问题。",
    icon: "survey",
  },
  citation_audit: {
    min: 1,
    max: 12,
    question: "写下需要核对的主张，可附论文名、实验数字或具体条件。",
    requireQuestion: true,
    action: "开始审计",
    description: "追查一项主张的原文支持、限定条件和缺证之处。",
    icon: "audit",
  },
  experiment_plan: {
    min: 1,
    max: 12,
    question: "写下你想验证的研究问题或假设。",
    requireQuestion: true,
    action: "生成实验方案",
    description: "参考论文方法和实验设置，起草验证方案。",
    icon: "experiment",
  },
  paper_review: {
    min: 1,
    max: 4,
    question: "这些论文研究了什么问题，使用了哪些方法，主要结果和局限是什么？",
    action: "开始精读",
    description: "逐篇提取研究问题、方法、主要结果和局限。",
    icon: "review",
  },
};

export function SkillLibrary({ active, choose }: { active: Workflow; choose: (workflow: Workflow) => void }) {
  return (
    <section className={styles.skillLibrary} aria-labelledby="research-skills-title">
      <div className={styles.sectionTop}>
        <h2 id="research-skills-title">科研技能 <span lang="en">Research Skills</span></h2>
        <a href="#rag-title" className={styles.quickSearch} onClick={(event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          choose("rag");
        }}
          aria-current={active === "rag" ? "location" : undefined}>全文问答 <ArrowRight size={15} aria-hidden="true" /></a>
      </div>
      <div className={styles.skillGrid}>
        {(Object.keys(skillConfiguration) as LaunchSkill[]).map((id) => {
          const skill = skillConfiguration[id];
          const Icon = skillIcons[id];
          return (
            <button key={id} type="button" className={styles.skillCard} aria-pressed={active === id}
              onClick={() => choose(id)} aria-controls="task-launcher">
              <span className={styles.skillIcon} data-icon={skill.icon} aria-hidden="true"><Icon size={18} /></span>
              <span className={styles.skillBody}>
                <strong>{skills[id]}</strong>
                <small>{skill.description}</small>
              </span>
              <ArrowRight size={13} className={styles.skillArrow} aria-hidden="true" />
            </button>
          );
        })}
      </div>
    </section>
  );
}
