from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import field_validator

from .config_support import get_model_config
from .contracts import ModelProfile, ShortText, StrictModel
from .deep_report import deep_report_markdown
from .deep_research import DeepResearch, DeepResearchRequest
from .harness.model import ModelFailure
from .run_store import Conflict

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["deep research"])


class DeepResearchTitle(StrictModel):
    title: ShortText

    @field_validator("title")
    @classmethod
    def single_line_title(cls, title: str) -> str:
        if len(title.splitlines()) != 1:
            raise ValueError("A task title must fit on one line.")
        return title


class DeepResearchReanalysis(StrictModel):
    model_profile: ModelProfile = "api"
    version_id: UUID | None = None


def get_deep(request: Request) -> DeepResearch:
    return DeepResearch(request.app.state.library, request.app.state.workbench_runs)


Deep = Annotated[DeepResearch, Depends(get_deep)]


@router.get("/deep-research")
def list_jobs(
    project_id: UUID, deep: Deep, include_archived: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 30, offset: Annotated[int, Query(ge=0)] = 0,
):
    try:
        return deep.list(str(project_id), include_archived=include_archived, limit=limit, offset=offset)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/deep-research", status_code=202)
def create_job(
    project_id: UUID, body: DeepResearchRequest, request: Request, deep: Deep,
    key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)] = None,
):
    model = (get_model_config(request.app.state.workbench_settings, body.model_profile)
             if body.model_profile != "offline" else None)
    try:
        return deep.create(str(project_id), body, key, model)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except (Conflict, ModelFailure) as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/deep-research/{run_id}")
def get_job(project_id: UUID, run_id: UUID, deep: Deep):
    try:
        return deep.detail(str(project_id), str(run_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.patch("/deep-research/{run_id}")
def rename_job(project_id: UUID, run_id: UUID, body: DeepResearchTitle, deep: Deep):
    try:
        return deep.rename(str(project_id), str(run_id), body.title)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.delete("/deep-research/{run_id}")
def archive_job(project_id: UUID, run_id: UUID, deep: Deep):
    try:
        return deep.set_archived(str(project_id), str(run_id), True)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error


@router.post("/deep-research/{run_id}/restore")
def restore_job(project_id: UUID, run_id: UUID, deep: Deep):
    try:
        return deep.set_archived(str(project_id), str(run_id), False)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.delete("/deep-research/{run_id}/history", status_code=204, response_class=Response)
def delete_job_history(project_id: UUID, run_id: UUID, deep: Deep) -> Response:
    try:
        deep.delete_history(str(project_id), str(run_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error
    return Response(status_code=204)


@router.post("/deep-research/{run_id}/reanalyze", status_code=202)
def reanalyze_job(
    project_id: UUID, run_id: UUID, request: Request, deep: Deep,
    body: DeepResearchReanalysis = DeepResearchReanalysis(),
    key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)] = None,
):
    model = get_model_config(request.app.state.workbench_settings, body.model_profile)
    try:
        version_id = str(body.version_id) if body.version_id is not None else None
        return deep.reanalyze(str(project_id), str(run_id), body.model_profile, version_id, key, model)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except (Conflict, ModelFailure) as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/deep-research/{run_id}/export/md")
def download_report(project_id: UUID, run_id: UUID, request: Request, deep: Deep) -> Response:
    job = get_job(project_id, run_id, deep)
    if job["result"] is None:
        raise HTTPException(409, "A research report is not available yet.")
    return Response(
        deep_report_markdown(job, str(request.base_url).rstrip("/")),
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="deep-research-{run_id}.md"'},
    )


@router.get("/deep-research/{run_id}/papers")
def get_job_papers(
    project_id: UUID, run_id: UUID, deep: Deep,
    limit: Annotated[int, Query(ge=1, le=100)] = 30, offset: Annotated[int, Query(ge=0)] = 0,
):
    try:
        return deep.items(str(project_id), str(run_id), limit, offset)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/deep-research/{run_id}/{action}")
def control_job(project_id: UUID, run_id: UUID, action: Literal["pause", "resume", "cancel"], deep: Deep):
    try:
        return deep.control(str(project_id), str(run_id), action)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error


@router.get("/paper-cards")
def list_cards(
    project_id: UUID, deep: Deep, q: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0)] = 0,
):
    try:
        return deep.cards(str(project_id), q, limit, offset)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/paper-cards/{card_id}")
def get_card(project_id: UUID, card_id: UUID, deep: Deep):
    try:
        return deep.card(str(project_id), str(card_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
