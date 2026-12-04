from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import StringConstraints, field_validator, model_validator

from .contracts import StrictModel
from .method_tree import MethodTreeStore
from .run_store import Conflict

router = APIRouter(prefix="/api/v1/projects/{project_id}/method-tree", tags=["method tree"])

MethodName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
MethodDescription = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class MethodTreeCreate(StrictModel):
    name: MethodName
    description: MethodDescription = ""
    parent_id: UUID | None = None

    @field_validator("name")
    @classmethod
    def single_line_name(cls, name: str) -> str:
        if len(name.splitlines()) != 1:
            raise ValueError("A method name must fit on one line.")
        return name


class MethodTreePatch(MethodTreeCreate):
    name: MethodName = ""

    @model_validator(mode="after")
    def require_update(self):
        if not self.model_fields_set:
            raise ValueError("Provide at least one method field to update.")
        return self


def get_method_tree(request: Request) -> MethodTreeStore:
    return MethodTreeStore(request.app.state.library.db)


MethodTree = Annotated[MethodTreeStore, Depends(get_method_tree)]


@router.get("")
def get_tree(project_id: UUID, tree: MethodTree):
    try:
        return tree.get(str(project_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("", status_code=201)
def create_node(project_id: UUID, body: MethodTreeCreate, tree: MethodTree):
    try:
        return tree.create(str(project_id), **body.model_dump(mode="json"))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error


@router.patch("/{node_id}")
def update_node(project_id: UUID, node_id: UUID, body: MethodTreePatch, tree: MethodTree):
    try:
        return tree.update(str(project_id), str(node_id), **body.model_dump(mode="json", exclude_unset=True))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error


@router.delete("/{node_id}")
def delete_node(project_id: UUID, node_id: UUID, tree: MethodTree):
    try:
        return tree.delete(str(project_id), str(node_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error


@router.put("/{node_id}/papers/{paper_id}")
def assign_paper(project_id: UUID, node_id: UUID, paper_id: UUID, tree: MethodTree):
    try:
        return tree.assign(str(project_id), str(node_id), str(paper_id), assigned=True)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.delete("/{node_id}/papers/{paper_id}")
def remove_paper(project_id: UUID, node_id: UUID, paper_id: UUID, tree: MethodTree):
    try:
        return tree.assign(str(project_id), str(node_id), str(paper_id), assigned=False)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
