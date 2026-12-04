import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { ChevronRight, FileText, FolderTree, Network, Plus, Sparkles } from "lucide-react";

import { errorMessage } from "./api";
import { MethodTreeMap } from "./method-tree-map";
import { PdfPathLink } from "./pdf-link";
import styles from "./method-tree-view.module.css";
import workspace from "./workspace.module.css";

type MethodNode = {
  id: string;
  parent_id: string | null;
  name: string;
  description: string;
  direct_count: number;
  subtree_count: number;
  paper_ids: string[];
};

type MethodPaper = { id: string; title: string; version_id: string | null };
type MethodNodeInput = { name: string; description: string; parent_id: string | null };
type MethodAssignment = {
  id: string;
  paper_id: string;
  path: string[];
  evidence: { field: string; quote: string; page?: number | null; pdf_path?: string; version_id?: string };
};

export type MethodTreeSnapshot = {
  nodes: MethodNode[];
  papers: MethodPaper[];
  unassigned_paper_ids: string[];
};

export type MethodTreeSuggestions = {
  paper_count: number;
  card_count?: number;
  classified_count: number;
  mechanism_count?: number;
  coarse_count?: number;
  unclassified_paper_ids: string[];
  no_card_paper_ids?: string[];
  skipped_count?: number;
  assignments: MethodAssignment[];
};

export type MethodTreeApi = {
  read: (signal?: AbortSignal) => Promise<MethodTreeSnapshot>;
  createNode: (input: MethodNodeInput) => Promise<MethodTreeSnapshot>;
  updateNode: (id: string, input: MethodNodeInput) => Promise<MethodTreeSnapshot>;
  deleteNode: (id: string) => Promise<MethodTreeSnapshot>;
  setMembership: (nodeId: string, paperId: string, assigned: boolean) => Promise<MethodTreeSnapshot>;
  suggest?: () => Promise<MethodTreeSuggestions>;
  applySuggestions?: (acceptedIds: string[]) => Promise<MethodTreeSnapshot>;
};

type Selection = { kind: "node" | "paper"; id: string } | { kind: "unassigned" };
type EditorState = { mode: "create" | "edit"; id?: string; data: MethodNodeInput };
type TreeIndex = ReturnType<typeof indexTree>;

function indexTree(snapshot?: MethodTreeSnapshot) {
  const byId = new Map(snapshot?.nodes.map((node) => [node.id, node]));
  const papers = new Map(snapshot?.papers.map((paper) => [paper.id, paper]));
  const children = new Map<string | null, MethodNode[]>();
  const memberships = new Map<string, MethodNode[]>();
  for (const node of byId.values()) {
    const siblings = children.get(node.parent_id) ?? [];
    siblings.push(node);
    children.set(node.parent_id, siblings);
    for (const paperId of node.paper_ids) {
      const classes = memberships.get(paperId) ?? [];
      classes.push(node);
      memberships.set(paperId, classes);
    }
  }
  return { byId, papers, children, memberships };
}

function ancestors(index: TreeIndex, node?: MethodNode): MethodNode[] {
  const result: MethodNode[] = [];
  while (node?.parent_id) {
    node = index.byId.get(node.parent_id);
    if (node) result.unshift(node);
  }
  return result;
}

function branch(index: TreeIndex, start?: MethodNode): MethodNode[] {
  const descendants = start ? [start] : [];
  for (let i = 0; i < descendants.length; i += 1) {
    descendants.push(...(index.children.get(descendants[i].id) ?? []));
  }
  return descendants;
}

function listPapers(index: TreeIndex, ids: Iterable<string>): MethodPaper[] {
  return Array.from(new Set(ids)).flatMap((id) => {
    const paper = index.papers.get(id);
    return paper ? [paper] : [];
  });
}

export function MethodTreeView({ api, onOpenPaper, onResearchBranch, onPrepareLibraryResearch, onHypothesizeBranch }: {
  api: MethodTreeApi;
  onOpenPaper?: (paper: MethodPaper) => void;
  onResearchBranch?: (papers: MethodPaper[], branchName: string) => void;
  onPrepareLibraryResearch?: () => void;
  onHypothesizeBranch?: (methodNodeId: string) => void;
}) {
  const [snapshot, setSnapshot] = useState<MethodTreeSnapshot>();
  const [selection, setSelection] = useState<Selection | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [showMap, setShowMap] = useState(false);
  const [query, setQuery] = useState("");
  const [editor, setEditor] = useState<EditorState>();
  const [deleting, setDeleting] = useState(false);
  const [suggestions, setSuggestions] = useState<MethodTreeSuggestions>();
  const [accepted, setAccepted] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [suggesting, setSuggesting] = useState(false);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const index = useMemo(() => indexTree(snapshot), [snapshot]);
  const roots = index.children.get(null) ?? [];
  const active = selection ?? (roots[0] ? { kind: "node", id: roots[0].id } as const : { kind: "unassigned" } as const);
  const selectedNode = active.kind === "node" ? index.byId.get(active.id) : undefined;
  const selectedPaper = active.kind === "paper" ? index.papers.get(active.id) : undefined;
  const descendants = branch(index, selectedNode);
  const descendantIds = new Set(descendants.map((node) => node.id));
  const branchPapers = listPapers(index, descendants.flatMap((node) => node.paper_ids));
  const researchPapers = branchPapers.filter((paper) => paper.version_id);
  const children = selectedNode ? index.children.get(selectedNode.id) ?? [] : [];
  const nodeTrail = ancestors(index, selectedNode);
  const unassigned = listPapers(index, snapshot?.unassigned_paper_ids ?? []);
  const needle = query.trim().toLocaleLowerCase();
  const matchingNodes = new Set<string>();
  if (needle) {
    for (const node of index.byId.values()) {
      if ((node.name + " " + node.description).toLocaleLowerCase().includes(needle)) {
        matchingNodes.add(node.id);
        for (const parent of ancestors(index, node)) matchingNodes.add(parent.id);
      }
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    api.read(controller.signal).then((result) => {
      if (!controller.signal.aborted) setSnapshot(result);
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api, attempt]);

  function choose(next: Selection) {
    setSelection(next);
    setEditor(undefined);
    setDeleting(false);
    if (next.kind === "node") {
      setExpanded((previous) => new Set([...previous, ...ancestors(index, index.byId.get(next.id)).map((item) => item.id)]));
    }
  }

  function toggle(set: Set<string>, id: string) {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  }

  async function mutate(change: () => Promise<MethodTreeSnapshot>, success: string, next?: (result: MethodTreeSnapshot) => void) {
    if (busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await change();
      setSnapshot(result);
      setMessage(success);
      next?.(result);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  async function generate() {
    if (!api.suggest || suggesting) return;
    setError("");
    setMessage("");
    setSuggesting(true);
    try {
      setSuggestions(await api.suggest());
      setAccepted(new Set());
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setSuggesting(false);
    }
  }

  function saveNode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editor || !editor.data.name.trim()) return;
    const input = { ...editor.data, name: editor.data.name.trim(), description: editor.data.description.trim() };
    if (editor.mode === "edit" && editor.id) {
      const id = editor.id;
      void mutate(() => api.updateNode(id, input), "分类已更新。", (result) => {
        setEditor(undefined);
        if (input.parent_id) {
          const freshIndex = indexTree(result);
          const parentIds = ancestors(freshIndex, freshIndex.byId.get(id)).map((node) => node.id);
          setExpanded((previous) => new Set([...previous, ...parentIds]));
        }
      });
    } else {
      void mutate(() => api.createNode(input), "分类已创建。", (result) => {
        const created = result.nodes.find((node) => !index.byId.has(node.id)
          && node.name === input.name && node.parent_id === input.parent_id);
        setEditor(undefined);
        if (created) choose({ kind: "node", id: created.id });
        const parentId = input.parent_id;
        if (parentId) setExpanded((previous) => new Set([...previous, parentId]));
      });
    }
  }

  function createNode(parent_id: string | null) {
    setDeleting(false);
    setEditor({ mode: "create", data: { name: "", description: "", parent_id } });
  }

  function renderBranch(parent: string | null) {
    const nodes = (index.children.get(parent) ?? []).filter((node) => !needle || matchingNodes.has(node.id));
    if (!nodes.length) return null;
    return (
      <ul className={styles.treeList}>
        {nodes.map((node) => {
          const hasChildren = (index.children.get(node.id) ?? []).length > 0;
          const open = Boolean(needle) || expanded.has(node.id);
          return (
            <li key={node.id}>
              <div className={styles.treeRow}>
                {hasChildren ? (
                  <button type="button" className={styles.disclosure} aria-expanded={open}
                    aria-label={(open ? "折叠 " : "展开 ") + node.name}
                    onClick={() => setExpanded((previous) => toggle(previous, node.id))}
                    disabled={Boolean(needle)}>
                    <ChevronRight size={15} aria-hidden="true" />
                  </button>
                ) : <span className={styles.leaf} />}
                <button type="button" className={styles.treeNode} aria-pressed={selectedNode?.id === node.id}
                  onClick={() => choose({ kind: "node", id: node.id })}>
                  <span>{node.name}</span><span className={styles.counter} title="分支内的论文数">{node.subtree_count}</span>
                </button>
              </div>
              {open && renderBranch(node.id)}
            </li>
          );
        })}
      </ul>
    );
  }

  return (
    <section className={styles.view} aria-labelledby="method-tree-title">
      <header className={styles.header}>
        <div>
          <h2 id="method-tree-title"><FolderTree aria-hidden="true" size={21} /> 方法树</h2>
          {snapshot && <p>{snapshot.nodes.length} 个分类 · {snapshot.papers.length} 篇论文</p>}
        </div>
        <div className={workspace.actions}>
          {api.suggest && api.applySuggestions && (
            <button type="button" disabled={suggesting || busy || loading} onClick={() => void generate()}>
              <Sparkles aria-hidden="true" size={15} /> {suggesting ? "正在检查分类依据…" : "从最新论文卡生成分类建议"}
            </button>
          )}
          <button type="button" disabled={busy || loading || !snapshot} onClick={() => createNode(null)}>
            <Plus aria-hidden="true" size={16} /> 新建顶层分类
          </button>
          {snapshot && snapshot.nodes.length > 0 && (
            <button type="button" aria-expanded={showMap} onClick={() => setShowMap(!showMap)}>
              <Network aria-hidden="true" size={16} /> {showMap ? "收起图谱总览" : "图谱总览"}
            </button>
          )}
        </div>
      </header>
      {loading && <p role="status">正在加载方法树…</p>}
      {message && <p className={styles.notice} role="status">{message}</p>}
      {error && <div className={styles.notice} role="alert">
        <p>{error}</p>
        {!snapshot && <button type="button" onClick={() => setAttempt((previous) => previous + 1)}>重新加载</button>}
      </div>}
      {suggestions && api.applySuggestions && (
        <section aria-label="分类建议" className={styles.suggestions}>
          <div className={styles.header}>
            <div>
              <h3>分类建议</h3>
              <p>
                覆盖 {suggestions.classified_count} / {suggestions.paper_count} 篇 · {suggestions.assignments.length} 项待应用
                {suggestions.card_count != null && " · " + suggestions.card_count + " 篇已有论文卡"}
                {Boolean(suggestions.skipped_count) && " · " + suggestions.skipped_count + " 项已有处理记录"}
              </p>
              {suggestions.mechanism_count != null && suggestions.coarse_count != null && (
                <p>细分类 {suggestions.mechanism_count} 篇 · 仅匹配大类 {suggestions.coarse_count} 篇</p>
              )}
            </div>
            <button type="button" disabled={busy} onClick={() => { setSuggestions(undefined); setAccepted(new Set()); }}>关闭建议</button>
          </div>
          {suggestions.assignments.length > 0 && <p>审核每条建议的分类依据。应用选中的条目时，系统保留已有手动归类和移除决定。</p>}
          {suggestions.assignments.length === 0 && <p>当前没有待应用的分类建议。</p>}
          {!!suggestions.no_card_paper_ids?.length && onPrepareLibraryResearch && (
            <button type="button" onClick={onPrepareLibraryResearch}>前往深度研究生成论文卡</button>
          )}
          {suggestions.assignments.length > 0 && (
            <>
              <div className={workspace.actions}>
                <button type="button" disabled={busy} onClick={() => setAccepted(new Set(suggestions.assignments.map((item) => item.id)))}>全选建议</button>
                <button type="button" disabled={busy || accepted.size === 0} onClick={() => setAccepted(new Set())}>清空选择</button>
              </div>
              <ul className={styles.suggestionList}>
                {suggestions.assignments.map((item) => (
                  <li key={item.id}>
                    <label>
                      <input type="checkbox" checked={accepted.has(item.id)} disabled={busy}
                        onChange={() => setAccepted((previous) => toggle(previous, item.id))} />
                      <span><strong>{index.papers.get(item.paper_id)?.title ?? item.paper_id}</strong><br />{item.path.join(" › ")}</span>
                    </label>
                    {item.evidence.quote && (
                      <details>
                        <summary>分类依据</summary>
                        <blockquote>{item.evidence.quote}</blockquote>
                        {item.evidence.pdf_path?.startsWith("/api/") ? (
                          <PdfPathLink path={item.evidence.pdf_path} title={index.papers.get(item.paper_id)?.title}>
                            {item.evidence.page ? "PDF 第 " + item.evidence.page + " 页" : "打开证据 PDF"}
                          </PdfPathLink>
                        ) : item.evidence.page && <small>PDF 第 {item.evidence.page} 页</small>}
                      </details>
                    )}
                  </li>
                ))}
              </ul>
              <button type="button" className={workspace.primary} disabled={busy || suggesting || accepted.size === 0}
                onClick={() => {
                  const apply = api.applySuggestions!;
                  void mutate(() => apply([...accepted]), "已应用选中的分类建议。", () => {
                    setSuggestions(undefined);
                    setAccepted(new Set());
                  });
                }}>应用已选建议（{accepted.size}）</button>
            </>
          )}
          {suggestions.unclassified_paper_ids.length > 0 && (
            <details>
              <summary>暂无分类建议的论文（{suggestions.unclassified_paper_ids.length}）</summary>
              <ul className={styles.simpleList}>
                {listPapers(index, suggestions.unclassified_paper_ids).map((paper) => (
                  <li key={paper.id}>
                    <button type="button" onClick={() => choose({ kind: "paper", id: paper.id })}>{paper.title}</button>
                    <small>{suggestions.no_card_paper_ids?.includes(paper.id) ? "暂无论文卡" : "未匹配内置分类"}</small>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      )}
      {snapshot && showMap && snapshot.nodes.length > 0 && (
        <MethodTreeMap snapshot={snapshot} focusedNodes={descendants}
          selected={active.kind !== "unassigned" ? active : undefined} onChoose={choose} />
      )}
      {snapshot && <div className={styles.layout}>
        <aside aria-label="分类目录" className={styles.sidebar}>
          <label>查找分类<input type="search" value={query} onChange={(event) => setQuery(event.currentTarget.value)} /></label>
          {roots.length === 0 && <p>新建分类后即可添加论文。</p>}
          {needle && matchingNodes.size === 0 && <p>没有匹配的分类。</p>}
          {renderBranch(null)}
          <button type="button" className={styles.treeNode} aria-pressed={active.kind === "unassigned"}
            onClick={() => choose({ kind: "unassigned" })}>
            <span>未分类论文</span><span className={styles.counter}>{unassigned.length}</span>
          </button>
        </aside>
        <div className={styles.main} id="method-tree-detail" tabIndex={-1}>
          {editor && (
            <form className={styles.editor} onSubmit={saveNode}>
              <h3>{editor.mode === "edit" ? "编辑分类" : "新建分类"}</h3>
              <label>分类名称<input value={editor.data.name} required maxLength={120}
                onChange={(event) => setEditor({ ...editor, data: { ...editor.data, name: event.currentTarget.value } })} /></label>
              <label>说明<textarea value={editor.data.description} rows={2} maxLength={2000}
                onChange={(event) => setEditor({ ...editor, data: { ...editor.data, description: event.currentTarget.value } })} /></label>
              <label>上级分类
                <select value={editor.data.parent_id ?? ""} onChange={(event) =>
                  setEditor({ ...editor, data: { ...editor.data, parent_id: event.currentTarget.value || null } })}>
                  <option value="">顶层分类</option>
                  {snapshot.nodes.filter((node) => editor.mode !== "edit" || !descendantIds.has(node.id)).map((node) =>
                    <option value={node.id} key={node.id}>{[...ancestors(index, node).map((parent) => parent.name), node.name].join(" › ")}</option>
                  )}
                </select>
              </label>
              <div className={workspace.actions}>
                <button type="submit" className={workspace.primary} disabled={busy || !editor.data.name.trim()}>保存分类</button>
                <button type="button" disabled={busy} onClick={() => setEditor(undefined)}>取消编辑</button>
              </div>
            </form>
          )}
          {selectedNode && (
            <section className={styles.detail} aria-label={selectedNode.name}>
              {nodeTrail.length > 0 && <nav className={styles.breadcrumb} aria-label="分类路径">
                {nodeTrail.map((node) => (
                  <button type="button" key={node.id} onClick={() => choose({ kind: "node", id: node.id })}>{node.name}</button>
                ))}
              </nav>}
              <div className={styles.header}>
                <div>
                  <h3>{selectedNode.name}</h3>
                  <p>直接归类 {selectedNode.direct_count} 篇 · 分支共 {selectedNode.subtree_count} 篇</p>
                </div>
                <div className={workspace.actions}>
                  {onResearchBranch && researchPapers.length > 0 && (
                    <button type="button" onClick={() => onResearchBranch(researchPapers, selectedNode.name)}>
                      研究此分支
                    </button>
                  )}
                  {onHypothesizeBranch && researchPapers.length > 0 &&
                    <button type="button" onClick={() => onHypothesizeBranch(selectedNode.id)}>从此分支生成研究假设</button>}
                  <button type="button" disabled={busy} onClick={() => createNode(selectedNode.id)}>新建子类</button>
                  <button type="button" disabled={busy} onClick={() => {
                    setDeleting(false);
                    setEditor({ mode: "edit", id: selectedNode.id, data: {
                      name: selectedNode.name, description: selectedNode.description, parent_id: selectedNode.parent_id,
                    } });
                  }}>编辑或移动</button>
                  {children.length === 0 && (
                    <button type="button" disabled={busy} onClick={() => setDeleting(!deleting)}>删除分类</button>
                  )}
                </div>
              </div>
              {selectedNode.description && <p className={styles.description}>{selectedNode.description}</p>}
              {deleting && <div className={styles.notice}>
                <p>删除「{selectedNode.name}」及其归类关系。论文仍保留在文献库。</p>
                <div className={workspace.actions}>
                  <button type="button" disabled={busy} onClick={() => void mutate(() => api.deleteNode(selectedNode.id), "分类已删除。", () => {
                    choose(selectedNode.parent_id ? { kind: "node", id: selectedNode.parent_id } : { kind: "unassigned" });
                  })}>确认删除</button>
                  <button type="button" disabled={busy} onClick={() => setDeleting(false)}>取消删除</button>
                </div>
              </div>}
              <MembershipForm key={"membership-" + selectedNode.id} name="加入此分类" disabled={busy}
                items={snapshot.papers.filter((paper) => !selectedNode.paper_ids.includes(paper.id))}
                onChoose={(paperId) => void mutate(() => api.setMembership(selectedNode.id, paperId, true), "论文已归类。")} />
              <RelationshipNetwork key={"network-" + selectedNode.id} name={selectedNode.name} kind="node"
                relatedNodes={children.map((node) => ({ id: node.id, name: node.name }))}
                relatedPapers={branchPapers} choose={choose} />
            </section>
          )}
          {selectedPaper && (
            <section className={styles.detail} aria-label={selectedPaper.title}>
              <div className={styles.header}>
                <div><h3>{selectedPaper.title}</h3><p>{(index.memberships.get(selectedPaper.id) ?? []).length} 个所属分类</p></div>
                {onOpenPaper && selectedPaper.version_id && (
                  <button type="button" onClick={() => onOpenPaper(selectedPaper)}>打开 PDF</button>
                )}
              </div>
              <MembershipForm key={"membership-" + selectedPaper.id} name="加入其他分类" disabled={busy}
                items={snapshot.nodes.filter((node) => !node.paper_ids.includes(selectedPaper.id))
                  .map((node) => ({ id: node.id, title: [...ancestors(index, node).map((parent) => parent.name), node.name].join(" › ") }))}
                onChoose={(nodeId) => void mutate(() => api.setMembership(nodeId, selectedPaper.id, true), "论文已归类。")} />
              <RelationshipNetwork key={"network-" + selectedPaper.id} name={selectedPaper.title} kind="paper"
                relatedNodes={(index.memberships.get(selectedPaper.id) ?? []).map((node) => ({
                  id: node.id, name: [...ancestors(index, node).map((parent) => parent.name), node.name].join(" › "),
                }))}
                relatedPapers={[]} choose={choose}
                remove={(nodeId) => void mutate(() => api.setMembership(nodeId, selectedPaper.id, false), "归类关系已移除。")}
                busy={busy} />
            </section>
          )}
          {active.kind === "unassigned" && (
            <section className={styles.detail} aria-label="未分类论文">
              <h3>未分类论文（{unassigned.length}）</h3>
              <PaperLinks papers={unassigned} onClick={(id) => choose({ kind: "paper", id })} empty="所有论文都已归类。" />
            </section>
          )}
        </div>
      </div>}
    </section>
  );
}

function MembershipForm({ name, items, onChoose, disabled }: {
  name: string;
  items: { id: string; title: string }[];
  onChoose: (id: string) => void;
  disabled: boolean;
}) {
  const [chosen, setChosen] = useState("");
  const [search, setSearch] = useState("");
  if (!items.length) return null;
  const matching = items.filter((item) => item.title.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  const value = matching.find((item) => item.id === chosen)?.id ?? "";
  return (
    <details className={styles.assign}>
      <summary>{name}</summary>
      <form onSubmit={(event) => { event.preventDefault(); if (value) onChoose(value); }}>
        <label>按名称筛选<input type="search" value={search} onChange={(event) => setSearch(event.currentTarget.value)} /></label>
        <label>选择归类对象<select value={value} onChange={(event) => setChosen(event.currentTarget.value)}>
          <option value="">{matching.length ? "请选择" : "没有匹配项"}</option>
          {matching.map((item) => <option value={item.id} key={item.id}>{item.title}</option>)}
        </select></label>
        <button type="submit" disabled={disabled || !value}>添加归类</button>
      </form>
    </details>
  );
}

function RelationshipNetwork({ name, kind, relatedNodes, relatedPapers, choose, remove, busy = false }: {
  name: string;
  kind: "node" | "paper";
  relatedNodes: Array<{ id: string; name: string }>;
  relatedPapers: MethodPaper[];
  choose: (selection: Selection) => void;
  remove?: (nodeId: string) => void;
  busy?: boolean;
}) {
  return (
    <section aria-label="关系网络" className={styles.networkShell}>
      <h4><Network aria-hidden="true" size={16} /> 关系网络</h4>
      <div className={styles.network}>
        <div className={styles.focus}>
          {kind === "node" ? <FolderTree size={18} aria-hidden="true" /> : <FileText size={18} aria-hidden="true" />}
          <strong>{name}</strong>
        </div>
        <div className={styles.neighbors}>
          {(relatedNodes.length > 0 || kind === "paper") && (
            <div className={styles.relations}>
              <h5>{kind === "paper" ? "所属分类" : "子分类"}</h5>
              {relatedNodes.length > 0 ? <ul className={styles.relationList}>
                {relatedNodes.map((node) => (
                  <li key={node.id}>
                    <button type="button" onClick={() => choose({ kind: "node", id: node.id })}>{node.name}</button>
                    {remove && <button type="button" className={workspace.textButton} disabled={busy}
                      aria-label={"移出 " + node.name} onClick={() => remove(node.id)}>移出</button>}
                  </li>
                ))}
              </ul> : <p>这篇论文尚未归类。</p>}
            </div>
          )}
          {kind === "node" && (
            <div className={styles.relations}>
              <h5>分支内的论文（{relatedPapers.length}）</h5>
              <PaperLinks papers={relatedPapers} onClick={(id) => choose({ kind: "paper", id })} empty="这个分支尚未归类论文。" />
            </div>
          )}
        </div>
      </div>
    </section>
  );
}

function PaperLinks({ papers, onClick, empty }: { papers: MethodPaper[]; onClick: (id: string) => void; empty: string }) {
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(12);
  const matching = papers.filter((paper) => paper.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  if (!papers.length) return <p>{empty}</p>;
  return (
    <div className={styles.paperLinks}>
      {papers.length > 12 && <label>筛选论文<input type="search" value={query} onChange={(event) => {
        setQuery(event.currentTarget.value);
        setLimit(12);
      }} /></label>}
      {matching.length === 0 && <p>没有匹配的论文。</p>}
      <ul className={styles.simpleList}>
        {matching.slice(0, limit).map((paper) => (
          <li key={paper.id}><button type="button" onClick={() => onClick(paper.id)}>{paper.title}</button></li>
        ))}
      </ul>
      {matching.length > limit && <button type="button" onClick={() => setLimit((previous) => previous + 12)}>
        显示更多（剩余 {matching.length - limit} 篇）
      </button>}
    </div>
  );
}
