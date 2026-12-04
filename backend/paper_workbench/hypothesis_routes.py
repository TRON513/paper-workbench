from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response

from .config_support import get_model_config
from .harness.model import ModelFailure
from .hypothesis_runs import HypothesisRequest, HypothesisRuns
from .run_store import Conflict

router = APIRouter(prefix="/api/v1/projects/{project_id}/hypothesis-runs", tags=["research hypotheses"])


def _runs(request: Request) -> HypothesisRuns:
    return HypothesisRuns(request.app.state.library, request.app.state.workbench_runs)


@router.post("", status_code=202)
def create_hypothesis_run(
    project_id: UUID, body: HypothesisRequest, request: Request,
    key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)] = None,
):
    try:
        model = get_model_config(request.app.state.workbench_settings, body.model_profile)
        return _runs(request).create(str(project_id), body, key, model)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except (Conflict, ModelFailure) as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("")
def list_hypothesis_runs(project_id: UUID, request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 30):
    try:
        return {"runs": _runs(request).list(str(project_id), limit)}
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/{run_id}")
def get_hypothesis_run(project_id: UUID, run_id: UUID, request: Request):
    try:
        return _runs(request).detail(str(project_id), str(run_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{run_id}/{action}")
def control_hypothesis_run(
    project_id: UUID, run_id: UUID, action: Literal["pause", "resume", "cancel"], request: Request,
):
    try:
        return _runs(request).control(str(project_id), str(run_id), action)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error


@router.delete("/{run_id}", status_code=204, response_class=Response)
def delete_hypothesis_run(project_id: UUID, run_id: UUID, request: Request) -> Response:
    try:
        _runs(request).delete(str(project_id), str(run_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error
    return Response(status_code=204)
