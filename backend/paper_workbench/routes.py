from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from .bibliography import normalized_arxiv, normalized_doi, normalized_source_url
from .config_support import MODEL_PROFILES, get_model_config
from .contracts import ReadingStatus, StrictModel
from .ingest import MAX_BIBTEX_BYTES, MAX_PDF_BYTES
from .library_store import LibraryStore, PaperConflict, ProjectHasActiveRuns

router = APIRouter(prefix="/api/v1/projects", tags=["research workbench"])


class ProjectInput(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


PaperTag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
AuthorName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
PaperTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Venue = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
SourceURL = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
Abstract = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=25000)]
BibtexKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Year = Annotated[int, Field(strict=True, ge=1000, le=9999)]


class PaperMetadataPatch(StrictModel):
    tags: list[PaperTag] = Field(default_factory=list, max_length=20)
    reading_status: ReadingStatus = "unread"
    title: PaperTitle = ""
    authors: list[AuthorName] = Field(default_factory=list, max_length=300)
    year: Year | None = None
    venue: Venue | None = None
    doi: Identifier | None = None
    arxiv_id: Identifier | None = None
    abstract: Abstract | None = None
    source_url: SourceURL | None = None
    bibtex_key: BibtexKey | None = None

    @field_validator("authors")
    @classmethod
    def one_author_per_line(cls, authors: list[str]) -> list[str]:
        if any(len(author.splitlines()) != 1 for author in authors):
            raise ValueError("Each author must fit on one line.")
        return authors

    @field_validator("doi", "arxiv_id", "source_url")
    @classmethod
    def normalize_reference(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        normalizer = {"doi": normalized_doi, "arxiv_id": normalized_arxiv, "source_url": normalized_source_url}
        normalized = normalizer[info.field_name](value)
        if normalized is None:
            raise ValueError(f"Provide a valid {info.field_name}.")
        return normalized

    @field_validator("tags")
    @classmethod
    def distinct_tags(cls, tags: list[str]) -> list[str]:
        unique = {}
        for tag in tags:
            if len(tag.splitlines()) != 1:
                raise ValueError("Tags must fit on one line.")
            unique.setdefault(tag.casefold(), tag)
        return list(unique.values())

    @model_validator(mode="after")
    def require_update(self):
        if not self.model_fields_set:
            raise ValueError("Provide at least one paper metadata field to update.")
        return self


def get_library(request: Request) -> LibraryStore:
    return request.app.state.library


Library = Annotated[LibraryStore, Depends(get_library)]


@router.get("")
def list_projects(library: Library):
    return library.projects()


@router.post("", status_code=201)
def create_project(body: ProjectInput, library: Library):
    return library.create_project(body.name)


@router.get("/capabilities")
def capabilities(request: Request):
    settings = request.app.state.workbench_settings
    model = get_model_config(settings, "api")
    profiles = [config for profile in MODEL_PROFILES if (config := get_model_config(settings, profile)) is not None]
    return {
        "model": model.label if model else None,
        "models": [{"id": config.profile, "label": config.label, "kind": "api" if config.is_remote else "local"}
                   for config in profiles],
        "default_model_profile": model.profile if model else None,
        "hybrid_configured": bool(settings.workbench_vector_url),
    }


@router.get("/{project_id}")
def get_project(project_id: UUID, library: Library):
    try:
        return library.project(str(project_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.patch("/{project_id}")
def rename_project(project_id: UUID, body: ProjectInput, library: Library):
    try:
        return library.rename_project(str(project_id), body.name)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: UUID, library: Library) -> Response:
    try:
        library.delete_project(str(project_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ProjectHasActiveRuns as error:
        raise HTTPException(409, {"code": "project_has_active_runs", "message": str(error)}) from error
    return Response(status_code=204)


@router.get("/{project_id}/papers")
def list_versions(project_id: UUID, library: Library):
    try:
        return library.versions(str(project_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@router.patch("/{project_id}/papers/{paper_id}")
def patch_paper_metadata(project_id: UUID, paper_id: UUID, body: PaperMetadataPatch, library: Library):
    try:
        return library.update_paper_metadata(str(project_id), str(paper_id), **body.model_dump(exclude_unset=True))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except PaperConflict as error:
        raise HTTPException(409, {"code": error.code, "message": str(error)}) from error


def _read_upload(pdf: UploadFile, bibtex: UploadFile | None) -> tuple[bytes, bytes | None]:
    pdf_bytes = pdf.file.read(MAX_PDF_BYTES + 1)
    bibtex_bytes = bibtex.file.read(MAX_BIBTEX_BYTES + 1) if bibtex is not None else None
    if len(pdf_bytes) > MAX_PDF_BYTES or (bibtex_bytes is not None and len(bibtex_bytes) > MAX_BIBTEX_BYTES):
        raise HTTPException(413, "The PDF or BibTeX exceeds the size limit.")
    return pdf_bytes, bibtex_bytes


@router.post("/{project_id}/imports/preview")
def preview_import(
    project_id: UUID,
    library: Library,
    pdf: Annotated[UploadFile, File()],
    bibtex: Annotated[UploadFile | None, File()] = None,
    bibtex_key: Annotated[str | None, Form(max_length=300)] = None,
):
    pdf_bytes, bibtex_bytes = _read_upload(pdf, bibtex)
    try:
        return library.preview_pdf(str(project_id), pdf.filename or "paper.pdf", pdf_bytes, bibtex_bytes, bibtex_key)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/{project_id}/imports", status_code=201)
def import_pdf(
    project_id: UUID,
    library: Library,
    response: Response,
    pdf: Annotated[UploadFile, File()],
    bibtex: Annotated[UploadFile | None, File()] = None,
    bibtex_key: Annotated[str | None, Form(max_length=300)] = None,
    preview_token: Annotated[str | None, Form(pattern=r"^[0-9a-f]{64}$")] = None,
):
    pdf_bytes, bibtex_bytes = _read_upload(pdf, bibtex)
    try:
        version, created = library.import_pdf(
            str(project_id), pdf.filename or "paper.pdf", pdf_bytes, bibtex_bytes, bibtex_key, preview_token=preview_token,
        )
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except PaperConflict as error:
        raise HTTPException(409, {"code": error.code, "message": str(error)}) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.status_code = 201 if created else 200
    return {"version": version, "created": created}


@router.get("/{project_id}/versions/{version_id}/pdf")
def get_pdf(project_id: UUID, version_id: UUID, library: Library):
    try:
        path = library.pdf(str(project_id), str(version_id))
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    return FileResponse(path, media_type="application/pdf", filename="paper.pdf", content_disposition_type="inline")


@router.get("/{project_id}/versions/{version_id}/passages")
def search_passages(
    project_id: UUID,
    version_id: UUID,
    library: Library,
    query: Annotated[str, Query(min_length=1, max_length=400)],
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
):
    try:
        return library.search_passages(str(project_id), str(version_id), query, limit)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/{project_id}/versions/{version_id}/pages/{page_index}")
def read_pdf_page(project_id: UUID, version_id: UUID, page_index: int, library: Library):
    try:
        return library.read_pdf_page(str(project_id), str(version_id), page_index)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
