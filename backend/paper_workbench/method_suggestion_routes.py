"""Preview and publish evidence-backed assignments from the latest paper cards."""

import hashlib
import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, StringConstraints

from .contracts import StrictModel
from .deep_method_inventory import build_method_inventory
from .library_store import LibraryStore
from .method_tree import MethodTreeStore
from .paper_cards import Passage, classification_passages
from .run_store import Conflict

router = APIRouter(prefix="/api/v1/projects/{project_id}/method-tree-suggestions", tags=["method tree"])
SuggestionId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class ApplySuggestions(StrictModel):
    assignment_ids: list[SuggestionId] = Field(min_length=1)


def _branch_key(path: list[str]) -> str:
    return json.dumps(path, ensure_ascii=False, separators=(",", ":"))


def project_suggestions(library: LibraryStore, project_id: str, *, include_resolved: bool = False) -> dict:
    library.check_project(project_id)
    with library.db.connect() as connection:
        connection.execute("BEGIN")
        rows = connection.execute(
            """SELECT p.id AS paper_id, p.title, v.id AS version_id, v.text_revision, c.card_json
               FROM papers p
               LEFT JOIN paper_versions v ON v.rowid = (
                   SELECT max(pv.rowid) FROM paper_versions pv
                   WHERE pv.project_id = p.project_id AND pv.paper_id = p.id
               )
               LEFT JOIN paper_card_revisions c ON c.rowid = (
                   SELECT candidate.rowid FROM paper_card_revisions candidate
                   WHERE candidate.project_id = p.project_id AND candidate.version_id = v.id
                     AND candidate.source_text_revision = v.text_revision
                   ORDER BY (candidate.status = 'generated') DESC, candidate.rowid DESC LIMIT 1
               )
               WHERE p.project_id = ? ORDER BY p.title COLLATE NOCASE, p.id""",
            (project_id,),
        ).fetchall()
        seeded = {row[0]: row[1] for row in connection.execute(
            "SELECT seed_key, node_id FROM method_tree_seed_nodes WHERE project_id = ?", (project_id,),
        )}
        resolved = {tuple(row) for row in connection.execute(
            "SELECT node_id, paper_id FROM method_tree_papers WHERE project_id = ?", (project_id,),
        )}

        def read_passages(version_id: str) -> list[Passage]:
            pages = [tuple(page) for page in connection.execute(
                "SELECT page_index, text FROM pdf_pages WHERE version_id = ? ORDER BY page_index", (version_id,),
            )]
            return classification_passages(pages)

        cards = [
            {**json.loads(row["card_json"]), "title": row["title"], "version_id": row["version_id"], "project_id": project_id}
            for row in rows if row["card_json"] is not None
        ]
        inventory = build_method_inventory(cards, read_passages=read_passages)

    by_version = {row["version_id"]: row for row in rows if row["version_id"] is not None}
    assignments = []
    for paper in inventory["papers"]:
        row = by_version[paper["version_id"]]
        for match in paper["matches"]:
            assignment = {
                "paper_id": row["paper_id"], "version_id": paper["version_id"],
                "text_revision": row["text_revision"], **match,
            }
            content = json.dumps(assignment, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            assignments.append({"id": hashlib.sha256(content.encode()).hexdigest(), **assignment})
    assigned = {assignment["paper_id"] for assignment in assignments}
    visible = [assignment for assignment in assignments if not any(
        key in seeded and seeded[key] is None
        for key in (_branch_key(assignment["path"][:depth]) for depth in range(1, len(assignment["path"]) + 1))
    ) and (seeded.get(_branch_key(assignment["path"])), assignment["paper_id"]) not in resolved]
    return {
        "paper_count": len(rows), "card_count": len(cards), "classified_count": len(assigned),
        "mechanism_count": inventory["mechanism_count"], "coarse_count": inventory["coarse_count"],
        "unclassified_paper_ids": [row["paper_id"] for row in rows if row["paper_id"] not in assigned],
        "no_card_paper_ids": [row["paper_id"] for row in rows if row["card_json"] is None],
        "assignments": assignments if include_resolved else visible,
        "skipped_count": len(assignments) - len(visible),
    }


@router.get("")
def preview(project_id: UUID, request: Request):
    try:
        return project_suggestions(request.app.state.library, str(project_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("")
def apply(project_id: UUID, body: ApplySuggestions, request: Request):
    project = str(project_id)
    library = request.app.state.library
    try:
        suggestions = project_suggestions(library, project, include_resolved=True)
        assignments = {item["id"]: item for item in suggestions["assignments"]}
        accepted = set(body.assignment_ids)
        if not accepted <= assignments.keys():
            raise Conflict("归类建议已更新，请刷新预览后重新选择。")
        branches = {}
        for assignment in suggestions["assignments"]:
            if assignment["id"] not in accepted:
                continue
            parent_key = None
            path = assignment["path"]
            for depth, name in enumerate(path, 1):
                key = _branch_key(path[:depth])
                branches.setdefault(key, {"key": key, "parent_key": parent_key, "name": name, "paper_ids": []})
                parent_key = key
            branches[parent_key]["paper_ids"].append(assignment["paper_id"])
        versions = {assignments[key]["paper_id"]: assignments[key]["version_id"] for key in accepted}
        text_revisions = {assignments[key]["version_id"]: assignments[key]["text_revision"] for key in accepted}
        return MethodTreeStore(library.db).seed(
            project, list(branches.values()), expected_versions=versions, expected_text_revisions=text_revisions,
        )
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error
