from __future__ import annotations

import asyncio
import json
from typing import Annotated, Literal
from uuid import UUID

import yaml
from fastapi import Depends, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from .contracts import MemoryInput, ReviewRequest, RunRequest, StrictModel
from .reporting import render_markdown, review_feedback
from .routes import Library, router
from .run_service import ModelUnavailable, RunService
from .run_store import Conflict, RunStore

ID = Annotated[UUID, "workbench entity ID"]
TERMINAL = {"awaiting_review", "completed", "failed", "cancelled"}


def get_runs(request: Request) -> RunStore:
    return request.app.state.workbench_runs


Runs = Annotated[RunStore, Depends(get_runs)]


def get_run_service(request: Request, library: Library, runs: Runs) -> RunService:
    return RunService(library, runs, request.app.state.workbench_settings)


RunApplication = Annotated[RunService, Depends(get_run_service)]


@router.get("/{project_id}/runs")
def list_runs(project_id: ID, library: Library, runs: Runs):
    try:
        library.check_project(str(project_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    return runs.list(str(project_id))


@router.post("/{project_id}/runs", status_code=202)
def create_run(
    project_id: ID, body: RunRequest, service: RunApplication,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)] = None,
):
    try:
        return service.create(str(project_id), body, key)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except ModelUnavailable as error:
        raise HTTPException(503, str(error)) from error


@router.get("/{project_id}/runs/{run_id}")
def get_run(project_id: ID, run_id: ID, runs: Runs):
    try:
        return runs.detail(str(project_id), str(run_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{project_id}/runs/{run_id}/cancel")
def cancel_run(project_id: ID, run_id: ID, runs: Runs):
    try:
        return runs.cancel(str(project_id), str(run_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error


@router.get("/{project_id}/runs/{run_id}/events")
async def stream_events(
    project_id: ID, run_id: ID, request: Request, runs: Runs,
    after: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[int | None, Header(alias="Last-Event-ID", ge=0)] = None,
):
    project, run = str(project_id), str(run_id)
    start = max(after, last_event_id or 0)
    try:
        initial = await run_in_threadpool(runs.events, project, run, start)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error

    async def stream():
        cursor = start
        status, events = initial
        idle = 0
        while not await request.is_disconnected():
            for event in events:
                cursor = event["seq"]
                yield f'id: {cursor}\nevent: trace\ndata: {json.dumps(event, ensure_ascii=False)}\n\n'
            if status in TERMINAL and len(events) < 100:
                yield f'event: done\ndata: {json.dumps({"status": status})}\n\n'
                break
            if not events:
                idle += 1
                if idle % 24 == 0:
                    yield ': keepalive\n\n'
                await asyncio.sleep(0.5)
            else:
                idle = 0
            status, events = await run_in_threadpool(runs.events, project, run, cursor)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/{project_id}/runs/{run_id}/report")
def get_report(project_id: ID, run_id: ID, runs: Runs, revision: Annotated[int | None, Query(ge=1)] = None):
    try:
        return runs.report(str(project_id), str(run_id), revision)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/{project_id}/runs/{run_id}/revisions")
def list_revisions(project_id: ID, run_id: ID, runs: Runs):
    try:
        return runs.revisions(str(project_id), str(run_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/{project_id}/runs/{run_id}/feedback")
def get_feedback(project_id: ID, run_id: ID, runs: Runs, revision: Annotated[int, Query(ge=1)]):
    project, run = str(project_id), str(run_id)
    try:
        confirmed = runs.report(project, run, revision)
        if confirmed["review_state"] != "confirmed":
            raise HTTPException(409, "Feedback is available for a confirmed revision.")
        draft = runs.report(project, run, confirmed["parent_revision"])
        return review_feedback(draft, confirmed)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{project_id}/runs/{run_id}/review")
def review(project_id: ID, run_id: ID, body: ReviewRequest, service: RunApplication, response: Response):
    try:
        result = service.review(str(project_id), str(run_id), body)
        if body.decision == "follow_up":
            response.status_code = 202
        return result
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/{project_id}/runs/{run_id}/export/{format}")
def export(
    project_id: ID, run_id: ID, format: Literal["md", "yaml"], runs: Runs, request: Request,
    revision: Annotated[int, Query(ge=1)], draft: bool = False,
):
    try:
        report = runs.report(str(project_id), str(run_id), revision)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    is_draft = report["review_state"] == "draft"
    if report["review_state"] != "confirmed" and not (is_draft and draft and format == "md"):
        raise HTTPException(409, "Confirm this report revision to export it.")
    content = (
        render_markdown(report, api_base=str(request.base_url).rstrip("/"))
        if format == "md" else yaml.safe_dump(report, allow_unicode=True, sort_keys=False)
    )
    media = "text/markdown" if format == "md" else "application/yaml"
    filename = f"evidence-{run_id}-r{revision}{'-draft' if is_draft else ''}.{format}"
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


class MemoryReview(StrictModel):
    state: Literal["confirmed", "revoked"]


@router.get("/{project_id}/memories")
def list_memories(project_id: ID, library: Library, runs: Runs):
    try:
        library.check_project(str(project_id))
        return runs.memories(str(project_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{project_id}/memories", status_code=201)
def propose_memory(project_id: ID, body: MemoryInput, runs: Runs):
    try:
        return runs.propose_memory(str(project_id), body.text)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.patch("/{project_id}/memories/{memory_id}")
def update_memory(project_id: ID, memory_id: ID, body: MemoryReview, runs: Runs):
    try:
        return runs.update_memory(str(project_id), str(memory_id), body.state)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except Conflict as error:
        raise HTTPException(409, str(error)) from error
