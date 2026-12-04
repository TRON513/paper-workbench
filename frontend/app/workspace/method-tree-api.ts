import { jsonOptions, projectPath, request } from "./api";
import type { MethodTreeApi } from "./method-tree-view";

export function methodTreeClient(projectId: string): MethodTreeApi {
  const project = projectPath(projectId);
  const root = project + "/method-tree";
  const suggestions = project + "/method-tree-suggestions";
  const node = (id: string) => root + "/" + encodeURIComponent(id);
  return {
    read: (signal) => request(root, { signal }),
    createNode: (input) => request(root, jsonOptions("POST", input)),
    updateNode: (id, input) => request(node(id), jsonOptions("PATCH", input)),
    deleteNode: (id) => request(node(id), { method: "DELETE" }),
    setMembership: (nodeId, paperId, assigned) => request(node(nodeId) + "/papers/" + encodeURIComponent(paperId),
      { method: assigned ? "PUT" : "DELETE" }),
    suggest: () => request(suggestions),
    applySuggestions: (acceptedIds) => request(suggestions, jsonOptions("POST", { assignment_ids: acceptedIds })),
  };
}
