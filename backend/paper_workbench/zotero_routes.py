from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, StringConstraints

from .library_store import PaperConflict
from .routes import Library
from .zotero import ITEM_KEY_PATTERN, LOCAL_API, ZoteroClient, ZoteroError

router = APIRouter(prefix="/api/v1/projects/{project_id}/zotero", tags=["Zotero"])
ItemKey = Annotated[str, StringConstraints(pattern=ITEM_KEY_PATTERN)]


class ZoteroImport(BaseModel):
    item_key: ItemKey
    attachment_key: ItemKey


def get_zotero() -> Iterator[ZoteroClient]:
    with httpx.Client(base_url=LOCAL_API, timeout=5, follow_redirects=False, trust_env=False) as client:
        yield ZoteroClient(client)


Zotero = Annotated[ZoteroClient, Depends(get_zotero)]


@contextmanager
def zotero_request(library: Library, project_id: UUID):
    try:
        library.check_project(str(project_id))
        yield
    except ZoteroError as error:
        raise HTTPException(error.status, {"code": error.code, "message": str(error)}) from error
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except PaperConflict as error:
        raise HTTPException(409, {"code": error.code, "message": str(error)}) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/collections")
def collections(project_id: UUID, library: Library, zotero: Zotero):
    with zotero_request(library, project_id):
        return {"collections": zotero.collections()}


@router.get("/collections/{collection_key}/preview")
def collection_preview(project_id: UUID, collection_key: ItemKey, library: Library, zotero: Zotero, recursive: bool = True):
    with zotero_request(library, project_id):
        sources = {
            (source["server_id"], source["item_key"], source["attachment_key"], source["item_version"],
             source["attachment_version"])
            for version in library.versions(str(project_id)) for source in version["zotero_sources"]
        }
        return zotero.collection_preview(collection_key, recursive, sources)


@router.get("/items")
def items(
    project_id: UUID, library: Library, zotero: Zotero,
    q: Annotated[str, Query(max_length=250)] = "",
    start: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    collection_key: ItemKey | None = None,
):
    with zotero_request(library, project_id):
        return zotero.list_items(q.strip(), start, limit, collection_key)


@router.get("/items/{item_key}/attachments")
def attachments(project_id: UUID, item_key: ItemKey, library: Library, zotero: Zotero):
    with zotero_request(library, project_id):
        return {"attachments": zotero.attachments(item_key)}


@router.post("/imports", status_code=201)
def import_pdf(project_id: UUID, body: ZoteroImport, library: Library, zotero: Zotero, response: Response):
    with zotero_request(library, project_id):
        pdf, metadata, source = zotero.read_attachment(body.item_key, body.attachment_key)
        version, created = library.import_zotero_pdf(str(project_id), pdf, metadata, source)
        response.status_code = 201 if created else 200
        return {"version": version, "created": created}
