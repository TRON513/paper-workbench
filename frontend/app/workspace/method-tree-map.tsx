import { useEffect, useMemo, useRef, useState } from "react";
import { FileText, FolderTree, Minus, Plus } from "lucide-react";

import type { MethodTreeSnapshot } from "./method-tree-view";
import styles from "./method-tree-view.module.css";
import workspace from "./workspace.module.css";

type Node = MethodTreeSnapshot["nodes"][number];
type Paper = MethodTreeSnapshot["papers"][number];
type Entity = { kind: "node" | "paper"; id: string };
type Point = { x: number; y: number };
type Item = Entity & Point & { name: string; count?: number };
type Edge = { from: Item; to: Item; kind: "branch" | "membership" };

const column = 238;
const cardWidth = 190;
const cardHeight = 37;
const row = 53;
const origin = 18;

function graph(nodes: Node[], papers: Paper[], showPapers: boolean) {
  const byParent = new Map<string | null, Node[]>();
  const nodeIds = new Set(nodes.map((node) => node.id));
  for (const node of nodes) {
    const parentId = node.parent_id && nodeIds.has(node.parent_id) ? node.parent_id : null;
    const siblings = byParent.get(parentId) ?? [];
    siblings.push(node);
    byParent.set(parentId, siblings);
  }
  const items: Item[] = [];
  const edges: Edge[] = [];
  const paperParents = new Map<string, Item[]>();
  let depth = 0;
  let nextRow = 0;

  function place(node: Node, level: number): Item {
    depth = Math.max(depth, level);
    const children = (byParent.get(node.id) ?? []).map((child) => place(child, level + 1));
    const y = children.length ? (children[0].y + children[children.length - 1].y) / 2 : origin + nextRow++ * row;
    const point: Item = { x: origin + level * column, y, kind: "node", id: node.id, name: node.name, count: node.subtree_count };
    items.push(point);
    for (const child of children) edges.push({ from: point, to: child, kind: "branch" });
    for (const paperId of node.paper_ids) {
      const parents = paperParents.get(paperId) ?? [];
      parents.push(point);
      paperParents.set(paperId, parents);
    }
    return point;
  }

  for (const root of byParent.get(null) ?? []) {
    place(root, 0);
    nextRow += 0.35;
  }
  // Papers with similar memberships are adjacent, reducing crossings at the paper column.
  const paperOrder = showPapers ? papers.flatMap((paper) => {
    const parents = paperParents.get(paper.id);
    if (!parents) return [];
    return [{ paper, parents, center: parents.reduce((sum, point) => sum + point.y, 0) / parents.length }];
  }).sort((a, b) => a.center - b.center || a.paper.title.localeCompare(b.paper.title)) : [];
  const paperColumn = origin + (depth + 1) * column;
  let previous = origin - row;
  for (const { paper, parents, center } of paperOrder) {
    const y = Math.max(center, previous + row);
    const point: Item = { x: paperColumn, y, kind: "paper", id: paper.id, name: paper.title };
    items.push(point);
    for (const parent of parents) edges.push({ from: parent, to: point, kind: "membership" });
    previous = y;
  }
  const width = (paperOrder.length ? paperColumn : origin + depth * column) + cardWidth + origin;
  const height = Math.max(140, origin + nextRow * row, previous + cardHeight + origin);
  return { items: items.sort((a, b) => a.x - b.x || a.y - b.y), edges, width, height };
}

function same(item: Entity, selected?: Entity) {
  return item.kind === selected?.kind && item.id === selected.id;
}

export function MethodTreeMap({ snapshot, focusedNodes, selected, onChoose }: {
  snapshot: MethodTreeSnapshot;
  focusedNodes: Node[];
  selected?: Entity;
  onChoose: (value: Entity) => void;
}) {
  const [zoom, setZoom] = useState(0.9);
  const [showPapers, setShowPapers] = useState(snapshot.papers.length <= 160);
  const [focusBranch, setFocusBranch] = useState(false);
  const [viewport, setViewport] = useState({ left: 0, top: 0, width: 0, height: 0 });
  const viewportRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const nodes = focusBranch && focusedNodes.length > 0 ? focusedNodes : snapshot.nodes;
  const scene = useMemo(() => graph(nodes, snapshot.papers, showPapers), [nodes, snapshot.papers, showPapers]);

  useEffect(() => {
    const container = viewportRef.current;
    if (!container) return;
    function measure() {
      if (!container) return;
      setViewport({ left: container.scrollLeft, top: container.scrollTop, width: container.clientWidth, height: container.clientHeight });
    }
    measure();
    container.addEventListener("scroll", measure, { passive: true });
    const resize = typeof ResizeObserver === "undefined" ? undefined : new ResizeObserver(measure);
    resize?.observe(container);
    return () => {
      container.removeEventListener("scroll", measure);
      resize?.disconnect();
    };
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !viewport.width || !viewport.height) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.ceil(viewport.width * ratio);
    canvas.height = Math.ceil(viewport.height * ratio);
    const context = canvas.getContext("2d");
    if (!context) return;
    context.setTransform(ratio * zoom, 0, 0, ratio * zoom, -viewport.left * ratio, -viewport.top * ratio);

    function paint(edge: Edge, active: boolean) {
      if (!context) return;
      const x1 = edge.from.x + cardWidth;
      const y1 = edge.from.y + cardHeight / 2;
      const y2 = edge.to.y + cardHeight / 2;
      const mid = (x1 + edge.to.x) / 2;
      context.beginPath();
      context.moveTo(x1, y1);
      context.bezierCurveTo(mid, y1, mid, y2, edge.to.x, y2);
      context.strokeStyle = active ? "#087560" : edge.kind === "branch" ? "#71988d" : "rgba(79, 99, 157, 0.28)";
      context.lineWidth = active ? 2.3 : edge.kind === "branch" ? 1.5 : 1.12;
      context.setLineDash(edge.kind === "membership" ? [3, 2] : []);
      context.stroke();
    }

    const active = scene.edges.filter((edge) => same(edge.from, selected) || same(edge.to, selected));
    for (const edge of scene.edges) {
      if (!same(edge.from, selected) && !same(edge.to, selected)) paint(edge, false);
    }
    for (const edge of active) paint(edge, true);
  }, [scene, selected, viewport, zoom]);

  const selectedInMap = scene.items.some((item) => same(item, selected));
  return (
    <section aria-label="图谱总览" className={styles.map}>
      <div className={workspace.actions}>
        <button type="button" aria-label="缩小图谱" disabled={zoom <= 0.45} onClick={() => setZoom((value) => Math.max(0.45, value - 0.15))}>
          <Minus size={14} aria-hidden="true" />
        </button>
        <button type="button" aria-label="放大图谱" disabled={zoom >= 1.35} onClick={() => setZoom((value) => Math.min(1.35, value + 0.15))}>
          <Plus size={14} aria-hidden="true" />
        </button>
        <output aria-label="图谱缩放比例">{Math.round(zoom * 100)}%</output>
        <button type="button" aria-pressed={showPapers} onClick={() => setShowPapers(!showPapers)}>显示论文节点</button>
        <button type="button" aria-pressed={focusBranch && focusedNodes.length > 0} disabled={!focusedNodes.length}
          onClick={() => setFocusBranch(!focusBranch)}>聚焦所选分支</button>
        {selectedInMap && <a href="#method-tree-detail">查看所选详情</a>}
      </div>
      <div className={styles.mapLegend}>
        <span>实线 · 分类层级</span><span>虚线 · 论文归属</span>
        <span>{scene.items.length} 个节点 · {scene.edges.length} 条关系</span>
      </div>
      <div className={styles.mapFrame}>
        <canvas className={styles.mapCanvas} ref={canvasRef} aria-hidden="true" />
        <div className={styles.mapViewport} tabIndex={0} role="region" aria-label="方法节点与论文节点" ref={viewportRef}>
          <div className={styles.mapExtent} style={{ width: scene.width * zoom, height: scene.height * zoom }}>
            <div className={styles.mapStage} style={{ width: scene.width, height: scene.height, transform: "scale(" + zoom + ")" }}>
              {scene.items.map((item) => (
                <button type="button" className={styles.mapNode} data-kind={item.kind} aria-pressed={same(item, selected)}
                  key={item.kind + "/" + item.id} title={item.name} aria-label={item.name}
                  style={{ left: item.x, top: item.y, width: cardWidth, height: cardHeight }} onClick={() => onChoose(item)}>
                  {item.kind === "node" ? <FolderTree size={14} aria-hidden="true" /> : <FileText size={14} aria-hidden="true" />}
                  <span>{item.name}</span>{item.count != null && <small>{item.count}</small>}
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
