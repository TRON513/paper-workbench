export const views = {
  ask: "论文问答", library: "文献库", "method-tree": "方法图谱", research: "研究任务", "deep-research": "深度研究",
  hypothesis: "研究假设", results: "研究成果",
};
export type View = keyof typeof views;
export type Location = {
  projectId: string; runId: string; deepRunId?: string; hypothesisRunId?: string;
  hypothesisSourceId?: string; hypothesisMethodId?: string; view: View; anchor?: string;
};

export function readLocation(): Location {
  const { search, hash } = window.location;
  const params = new URLSearchParams(search);
  const runId = params.get("run") ?? "";
  const requestedView = params.get("view");
  const view = hash === "#rag-title" ? "ask" : requestedView && Object.hasOwn(views, requestedView)
    ? requestedView as View : runId || hash === "#history-title" ? "results"
      : hash === "#project-library" ? "library" : params.has("project") ? "research" : "ask";
  const hypothesisSourceId = params.get("hypothesis-source") || undefined;
  return {
    projectId: params.get("project") ?? "", runId, deepRunId: params.get("deep-run") ?? "",
    hypothesisRunId: params.get("hypothesis-run") || undefined, hypothesisSourceId,
    hypothesisMethodId: hypothesisSourceId ? undefined : params.get("hypothesis-method") || undefined,
    view, anchor: hash,
  };
}

export function locationHref(location: Location) {
  const params = new URLSearchParams({ view: location.view });
  if (location.projectId) params.set("project", location.projectId);
  if (location.runId) params.set("run", location.runId);
  if (location.deepRunId) params.set("deep-run", location.deepRunId);
  if (location.hypothesisRunId) params.set("hypothesis-run", location.hypothesisRunId);
  if (location.hypothesisSourceId) params.set("hypothesis-source", location.hypothesisSourceId);
  else if (location.hypothesisMethodId) params.set("hypothesis-method", location.hypothesisMethodId);
  return "?" + params.toString() + (location.anchor ?? "");
}
