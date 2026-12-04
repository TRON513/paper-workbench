"use client";

import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { errorMessage, jsonOptions, projectPath, request } from "./api";
import type { Project, ProjectDetails } from "./api";
import styles from "./workspace.module.css";

const projectsPath = "/api/v1/projects";

export function ProjectPicker({ projects, current, notice, choose, added, renamed, deleted }: {
  projects: Project[];
  current: string;
  notice: string;
  choose: (id: string) => void;
  added: (project: Project) => void;
  renamed: (project: Project) => void;
  deleted: (id: string) => void;
}) {
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
  const [showCreate, setShowCreate] = useState(false);
  const [manageId, setManageId] = useState("");

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (adding) return;
    const name = String(new FormData(event.currentTarget).get("name") ?? "").trim();
    if (!name) return;
    setAdding(true);
    setError("");
    try {
      added(await request<Project>(projectsPath, jsonOptions("POST", { name })));
      setShowCreate(false);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setAdding(false);
    }
  }

  return (
    <section aria-labelledby="project-title">
      <div className={styles.sectionTop}>
        <h2 id="project-title">项目</h2>
        <button type="button" className={styles.textButton} onClick={() => setShowCreate(!showCreate)}>{showCreate ? "收起" : "＋ 新建"}</button>
      </div>
      {projects.length > 0 && (
        <label><span className={styles.screenReader}>切换项目</span>
          <select value={current} onChange={(event) => choose(event.currentTarget.value)}>
            {!current && <option value="">选择项目</option>}
            {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
          </select>
        </label>
      )}
      {current && <button type="button" aria-haspopup="dialog" onClick={() => setManageId(current)}>管理项目</button>}
      {(showCreate || !projects.length) && (
        <form className={styles.stack} onSubmit={create}>
          <label>项目名称<input name="name" required maxLength={120} placeholder="输入研究主题或项目名称" /></label>
          <button className={styles.primary} type="submit" disabled={adding}>{adding ? "创建中…" : "创建项目"}</button>
        </form>
      )}
      {notice && <p className={styles.statusText} role="status">{notice}</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
      {manageId && <ProjectManagement key={manageId} projectId={manageId} onClose={() => setManageId("")}
        onRenamed={renamed} onDeleted={(id) => { setManageId(""); deleted(id); }} />}
    </section>
  );
}

function ProjectManagement({ projectId, onClose, onRenamed, onDeleted }: {
  projectId: string;
  onClose: () => void;
  onRenamed: (project: Project) => void;
  onDeleted: (id: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancelDelete = useRef<HTMLButtonElement>(null);
  const [project, setProject] = useState<ProjectDetails>();
  const [name, setName] = useState("");
  const [confirmation, setConfirmation] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const path = projectPath(projectId);

  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
    const controller = new AbortController();
    request<ProjectDetails>(path, { signal: controller.signal }).then((details) => {
      if (controller.signal.aborted) return;
      setProject(details);
      setName(details.name);
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    });
    return () => controller.abort();
  }, [path]);

  useEffect(() => {
    if (confirmation) cancelDelete.current?.focus();
  }, [confirmation]);

  async function rename(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const newName = name.trim();
    if (!project || !newName || newName === project.name || busy) return;
    setBusy(true);
    setError("");
    try {
      onRenamed(await request<Project>(path, jsonOptions("PATCH", { name: newName })));
      dialog.current?.close();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!confirmation || busy) return;
    setBusy(true);
    setError("");
    try {
      await request<void>(path, { method: "DELETE" });
      dialog.current?.close();
      onDeleted(projectId);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog ref={dialog} className={styles.dialog} aria-labelledby="project-management-title"
      aria-describedby={confirmation ? "project-delete-summary" : undefined}
      onClose={onClose} onCancel={(event) => { if (busy) event.preventDefault(); }}>
      <div className={styles.sectionTop}>
        <h2 id="project-management-title">{confirmation ? "删除项目" : "管理项目"}</h2>
        {!confirmation && <button type="button" disabled={busy} onClick={() => dialog.current?.close()}>关闭</button>}
      </div>
      {project ? confirmation ? (
        <>
          <p id="project-delete-summary" className={styles.projectSummary}>将从工作台删除「{project.name}」及其中的 {project.paper_count} 篇论文、
            {" "}{project.run_count} 条研究任务，以及相关报告、论文卡、分类和项目记忆。</p>
          <p className={styles.projectSummary}>Zotero 原件和其他项目引用的 PDF 会保留。</p>
          <div className={styles.actions}>
            <button ref={cancelDelete} type="button" disabled={busy} onClick={() => { setConfirmation(false); setError(""); }}>返回</button>
            <button type="button" disabled={busy} className={styles.dangerButton} onClick={() => void remove()}>
              {busy ? "删除中…" : "确认删除项目"}
            </button>
          </div>
        </>
      ) : (
        <form className={styles.stack} onSubmit={rename}>
          <p className={styles.projectSummary}>{project.paper_count} 篇论文 · {project.run_count} 条研究任务</p>
          {project.active_run_count > 0 &&
            <p className={styles.projectSummary}>{project.active_run_count} 条后台任务尚未结束。请先完成或取消这些任务，再删除项目。</p>}
          <label>项目名称
            <input value={name} onChange={(event) => setName(event.currentTarget.value)} required maxLength={120} disabled={busy} />
          </label>
          <div className={styles.actions}>
            <button type="submit" className={styles.primary} disabled={busy || !name.trim() || name.trim() === project.name}>
              {busy ? "保存中…" : "保存名称"}
            </button>
            <button type="button" className={styles.dangerButton} disabled={busy || project.active_run_count > 0}
              onClick={() => { setConfirmation(true); setError(""); }}>删除项目</button>
          </div>
        </form>
      ) : !error && <p className={styles.help} role="status">正在加载项目…</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
    </dialog>
  );
}
