from __future__ import annotations

import hashlib
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from paper_workbench.config import Settings
from paper_workbench.api import create_app
from paper_workbench.zotero import COLLECTIONS, ZoteroClient
from paper_workbench.zotero_routes import get_zotero
from test_workbench import PROJECTS, create_project, make_pdf

ITEM = "234ABCDI"
SECOND = "345BCDEF"
ATTACHMENT = "456CDEFI"
FOREIGN_ATTACHMENT = "567DEFGH"
SNAPSHOT = "678EFGHJ"
STANDALONE = "678EFGHK"
COLLECTION = "234ABCDF"
SUBCOLLECTION = "234ABCDG"
GRANDCHILD = "234ABCDH"
DELETED = "234ABCDE"
ITEM_TITLE = 'Pruning "notes" — 文献复现'
ATTACHMENT_TITLE = "作者版 PDF"
FILENAME = "原文 2026.pdf"
SERVER_ID = "TestServer42"
API_ROOT = "/api/users/0/items"


class ZoteroFixture:
    def __init__(self, pdf: Path):
        self.pdf = pdf
        self.attachment_version = 21
        self.disabled = False
        self.preview_fixture = False
        self.preview_server_change = False
        self.standalone_fixture = False
        self.requests: list[httpx.Request] = []
        self.item = {
            "key": ITEM,
            "version": 12,
            "itemType": "journalArticle",
            "title": ITEM_TITLE,
            "date": "2026-01-03",
            "creators": [
                {"creatorType": "author", "firstName": "Min", "lastName": "Zhang"},
                {"creatorType": "author", "name": "视觉实验室"},
            ],
        }

    @staticmethod
    def item_response(data: dict) -> dict:
        return {"key": data["key"], "version": data["version"], "data": data}

    def attachment(self, key: str, parent: str, *, content_type: str = "application/pdf") -> dict:
        return self.item_response({
            "key": key,
            "version": self.attachment_version,
            "itemType": "attachment",
            "parentItem": parent,
            "title": ATTACHMENT_TITLE,
            "contentType": content_type,
            "linkMode": "imported_file",
            "filename": FILENAME,
        })

    def standalone(self) -> dict:
        record = self.attachment(STANDALONE, "")
        record["data"].pop("parentItem")
        record["data"].update(title="Full Text PDF", url="https://example.org/files/supplement.pdf")
        return record

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.method == "GET", "Zotero integration should use only read requests"
        headers = {"Zotero-API-Version": "3", "Zotero-Server-ID": SERVER_ID}
        if self.disabled:
            return httpx.Response(403, headers=headers, text=f"Local API disabled, sensitive path: {self.pdf}")
        path = request.url.path
        if path.rstrip("/") == "/api":
            return httpx.Response(200, headers=headers, text="Zotero API")
        if path == COLLECTIONS:
            assert request.url.params["format"] == "json"
            collection_entries = [
                {"key": COLLECTION, "name": "多模态", "parentCollection": False},
                {"key": SUBCOLLECTION, "name": "模型效率", "parentCollection": COLLECTION},
            ]
            if self.preview_fixture:
                collection_entries.append({"key": GRANDCHILD, "name": "剪枝", "parentCollection": SUBCOLLECTION})
            start = int(request.url.params["start"])
            page = [{"key": row["key"], "data": row} for row in collection_entries[start:start + 1]]
            return httpx.Response(200, headers={**headers, "Total-Results": str(len(collection_entries))}, json=page)
        if self.preview_fixture and path.startswith(f"{COLLECTIONS}/") and path.endswith("/items/top"):
            collection_key = path.split("/")[-3]
            other = {"key": SECOND, "version": 3, "itemType": "preprint", "title": "Metadata only"}
            deleted = {"key": DELETED, "version": 8, "itemType": "journalArticle", "title": "Removed item"}
            if self.preview_server_change and collection_key == GRANDCHILD:
                headers["Zotero-Server-ID"] = "different-local-library"
            raw = {
                COLLECTION: [self.item],
                SUBCOLLECTION: [{"key": SNAPSHOT, "itemType": "note", "version": 1}, self.item, other],
                GRANDCHILD: [other, deleted],
            }[collection_key]
            if self.standalone_fixture and collection_key == SUBCOLLECTION:
                raw.append(self.standalone()["data"])
            start = int(request.url.params["start"])
            return httpx.Response(200, headers={**headers, "Total-Results": str(len(raw))},
                                  json=list(map(self.item_response, raw[start:start + 1])))
        if path == f"{COLLECTIONS}/{SUBCOLLECTION}/items/top":
            assert request.url.params["q"] in {"visual", "fixture"}
            items = [self.item_response(self.item)]
            if self.standalone_fixture:
                items.append(self.standalone())
            return httpx.Response(200, headers={**headers, "Total-Results": str(len(items))}, json=items)
        if path == f"{API_ROOT}/top":
            assert request.url.params["format"] == "json"
            assert "itemType" not in request.url.params
            start = int(request.url.params["start"])
            limit = int(request.url.params["limit"])
            second = {"key": SECOND, "version": 3, "itemType": "preprint", "title": "No date", "creators": []}
            query = request.url.params["q"]
            if query == '"notes" 文献':
                items = [self.item_response(item) for item in (self.item, second)]
            else:
                assert query == "mixed"
                attachment = self.attachment(ATTACHMENT, ITEM)
                del attachment["data"]["parentItem"]
                items = [attachment, *map(self.item_response, [
                    {"key": "6789GHIJ", "version": 4, "itemType": "note", "title": "Standalone note"},
                    {"key": "789HIJKL", "version": 5, "itemType": "annotation", "title": "PDF annotation"},
                    {**second, "key": "89IJKLMN", "parentItem": ITEM},
                    self.item,
                ])]
            return httpx.Response(200, headers={**headers, "Total-Results": str(len(items))}, json=items[start:start + limit])
        if path == f"{API_ROOT}/{ITEM}":
            return httpx.Response(200, headers=headers, json=self.item_response(self.item))
        if path == f"{API_ROOT}/{ITEM}/children":
            return httpx.Response(200, headers=headers, json=[
                self.attachment(ATTACHMENT, ITEM),
                self.attachment(SNAPSHOT, ITEM, content_type="text/html"),
            ])
        if self.preview_fixture and path == f"{API_ROOT}/{SECOND}/children":
            return httpx.Response(200, headers=headers, json=[])
        if self.preview_fixture and path == f"{API_ROOT}/{DELETED}/children":
            return httpx.Response(404, headers=headers)
        if path == f"{API_ROOT}/{ATTACHMENT}":
            return httpx.Response(200, headers=headers, json=self.attachment(ATTACHMENT, ITEM))
        if path == f"{API_ROOT}/{FOREIGN_ATTACHMENT}":
            return httpx.Response(200, headers=headers, json=self.attachment(FOREIGN_ATTACHMENT, SECOND))
        if path == f"{API_ROOT}/{ATTACHMENT}/file/view/url":
            return httpx.Response(200, headers=headers, text=self.pdf.as_uri())
        if self.standalone_fixture:
            if path == f"{API_ROOT}/{STANDALONE}":
                return httpx.Response(200, headers=headers, json=self.standalone())
            if path == f"{API_ROOT}/{STANDALONE}/children":
                return httpx.Response(200, headers=headers, json=[])
            if path == f"{API_ROOT}/{STANDALONE}/file/view/url":
                return httpx.Response(200, headers=headers, text=self.pdf.as_uri())
        pytest.fail(f"Unexpected Zotero request: {path}")


@pytest.fixture
def zotero_workbench(tmp_path):
    workbench_dir = tmp_path / "workbench"
    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=workbench_dir)
    app = create_app(settings)
    pdf = tmp_path / FILENAME
    pdf.write_bytes(make_pdf(["First paper revision."]))
    zotero_fixture = ZoteroFixture(pdf)
    with TestClient(app) as api, httpx.Client(
        transport=httpx.MockTransport(zotero_fixture), base_url="http://127.0.0.1:23119",
    ) as client:
        zotero = ZoteroClient(client)
        app.dependency_overrides[get_zotero] = lambda: zotero
        project = create_project(api, "Library imports")
        assert api.get("/reports").status_code == 404
        assert (workbench_dir / "workbench.sqlite").is_file()
        yield api, project, zotero_fixture


def test_zotero_lists_items_and_pdf_attachments(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}/zotero/items"
    first = api.get(base, params={"q": '"notes" 文献', "limit": 1, "start": 0})
    assert first.status_code == 200, first.text
    assert first.json() == {"items": [{
        "key": ITEM, "title": ITEM_TITLE, "item_type": "journalArticle",
        "creators": ["Min Zhang", "视觉实验室"], "year": "2026",
    }], "next_start": 1}
    second = api.get(base, params={"q": '"notes" 文献', "limit": 1, "start": 1})
    assert second.status_code == 200, second.text
    assert second.json()["items"][0]["year"] is None
    assert second.json()["next_start"] is None

    attachments = api.get(f"{base}/{ITEM}/attachments")
    assert attachments.status_code == 200, attachments.text
    assert attachments.json() == {
        "attachments": [{"key": ATTACHMENT, "title": ATTACHMENT_TITLE, "filename": FILENAME}],
    }
    assert str(zotero.pdf) not in attachments.text and "file://" not in attachments.text


def test_zotero_lists_nested_collections_and_searches_within_one(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}/zotero"
    collections = api.get(f"{base}/collections")
    assert collections.status_code == 200
    assert collections.json() == {"collections": [
        {"key": COLLECTION, "name": "多模态", "parent_key": None},
        {"key": SUBCOLLECTION, "name": "模型效率", "parent_key": COLLECTION},
    ]}
    assert [request.url.params["start"] for request in zotero.requests] == ["0", "1"]
    items = api.get(f"{base}/items", params={"q": "visual", "collection_key": SUBCOLLECTION})
    assert items.status_code == 200
    assert [item["key"] for item in items.json()["items"]] == [ITEM]
    invalid_collection = api.get(f"{base}/items", params={"collection_key": "../../bad"})
    assert invalid_collection.status_code == 422
    assert len(zotero.requests) == 3


def test_zotero_collection_preview_recurses_deduplicates_and_preserves_provenance(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}/zotero"
    path = f"{base}/collections/{COLLECTION}/preview"
    zotero.preview_fixture = True
    response = api.get(path)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["collection_keys"] == [COLLECTION, SUBCOLLECTION, GRANDCHILD]
    assert [item["key"] for item in preview["items"]] == [ITEM, SECOND, DELETED]
    first, missing, unavailable = preview["items"]
    assert first["collection_keys"] == [COLLECTION, SUBCOLLECTION]
    assert first["status"] == "ready" and first["attachments"] == [{
        "key": ATTACHMENT, "title": ATTACHMENT_TITLE, "filename": FILENAME, "status": "ready",
    }]
    assert missing["collection_keys"] == [SUBCOLLECTION, GRANDCHILD]
    assert missing["status"] == "missing_pdf" and missing["attachments"] == []
    assert unavailable["status"] == "unavailable" and unavailable["error"]["code"] == "zotero_not_found"
    assert api.get(f"{PROJECTS}/{project}/papers").json() == []
    assert all("/file/view/url" not in request.url.path for request in zotero.requests)
    assert sum(request.url.path == f"{API_ROOT}/{ITEM}/children" for request in zotero.requests) == 1
    assert str(zotero.pdf) not in response.text and "server_id" not in response.text
    flat = api.get(path, params={"recursive": False}).json()
    assert flat["collection_keys"] == [COLLECTION]
    assert [item["key"] for item in flat["items"]] == [ITEM]

    result = api.post(f"{base}/imports", json={"item_key": ITEM, "attachment_key": ATTACHMENT})
    assert result.status_code == 201, result.text
    again = api.get(path).json()["items"][0]
    assert again["status"] == again["attachments"][0]["status"] == "imported"
    zotero.attachment_version += 1
    assert api.get(path).json()["items"][0]["status"] == "ready"
    same_pdf = api.post(f"{base}/imports", json={"item_key": ITEM, "attachment_key": ATTACHMENT})
    assert same_pdf.status_code == 200 and not same_pdf.json()["created"]
    assert same_pdf.json()["version"]["zotero_sources"][0]["attachment_version"] == 22
    assert api.get(path).json()["items"][0]["status"] == "imported"
    zotero.attachment_version -= 1
    older = api.post(f"{base}/imports", json={"item_key": ITEM, "attachment_key": ATTACHMENT})
    assert older.status_code == 200 and older.json()["version"]["zotero_sources"][0]["attachment_version"] == 22
    other_project = create_project(api, "Different project")
    other = api.get(f"{PROJECTS}/{other_project}/zotero/collections/{COLLECTION}/preview").json()
    assert other["items"][0]["status"] == "ready"


def test_zotero_collection_preview_returns_fatal_scope_and_connection_errors(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    zotero.preview_fixture = True
    base = f"{PROJECTS}/{project}/zotero/collections"
    missing = api.get(f"{base}/ABCDEFGH/preview")
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "zotero_collection_not_found"
    zotero.preview_server_change = True
    switched = api.get(f"{base}/{COLLECTION}/preview")
    assert switched.status_code == 502 and switched.json()["detail"]["code"] == "zotero_library_changed"
    zotero.disabled = True
    disabled = api.get(f"{base}/{COLLECTION}/preview")
    assert disabled.status_code == 503 and disabled.json()["detail"]["code"] == "zotero_disabled"


def test_zotero_standalone_pdf_collection_import_preserves_pdf_and_provenance(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    zotero.standalone_fixture = zotero.preview_fixture = True
    base = f"{PROJECTS}/{project}/zotero"
    path = f"{base}/collections/{SUBCOLLECTION}/preview"
    preview = api.get(path).json()["items"]
    standalone = next(item for item in preview if item["key"] == STANDALONE)
    assert standalone["title"] == Path(FILENAME).stem
    assert standalone["attachments"] == [{
        "key": STANDALONE, "title": Path(FILENAME).stem, "filename": FILENAME, "status": "ready",
    }]
    assert all("/file/view/url" not in request.url.path for request in zotero.requests)
    assert not any(request.url.path == f"{API_ROOT}/{STANDALONE}/children" for request in zotero.requests)

    rejected = api.post(f"{base}/imports", json={"item_key": ATTACHMENT, "attachment_key": ATTACHMENT})
    assert rejected.status_code == 404
    rejected_mismatch = api.post(f"{base}/imports", json={"item_key": ITEM, "attachment_key": STANDALONE})
    assert rejected_mismatch.status_code == 404
    assert all("/file/view/url" not in request.url.path for request in zotero.requests)

    request = {"item_key": STANDALONE, "attachment_key": STANDALONE}
    archived = api.post(f"{base}/imports", json=request)
    assert archived.status_code == 201, archived.text
    version = archived.json()["version"]
    assert version["title"] == Path(FILENAME).stem
    assert version["sha256"] == hashlib.sha256(zotero.pdf.read_bytes()).hexdigest()
    assert version["zotero_sources"] == [{
        "item_key": STANDALONE, "attachment_key": STANDALONE, "server_id": SERVER_ID,
        "item_version": 21, "attachment_version": 21,
    }]
    assert api.post(f"{base}/imports", json=request).status_code == 200
    existing = next(item for item in api.get(path).json()["items"] if item["key"] == STANDALONE)
    assert existing["status"] == "imported"


def test_zotero_standalone_is_visible_in_collection_search_and_attachments(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    zotero.standalone_fixture = True
    base = f"{PROJECTS}/{project}/zotero"
    search = api.get(f"{base}/items", params={"q": "fixture", "collection_key": SUBCOLLECTION})
    assert [item["key"] for item in search.json()["items"]] == [ITEM, STANDALONE]
    result = api.get(f"{base}/items/{STANDALONE}/attachments")
    assert result.json()["attachments"] == [{"key": STANDALONE, "title": "Full Text PDF", "filename": FILENAME}]


def test_zotero_standalone_import_prefers_embedded_title(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    zotero.standalone_fixture = True
    # An incremental Info dictionary preserves byte offsets of the fixture page objects.
    content = zotero.pdf.read_bytes()
    previous = int(re.search(rb"startxref\s+(\d+)", content)[1])
    info_offset = len(content)
    content += b"6 0 obj\n<< /Title (Actual Vision-Language Research Title) >>\nendobj\n"
    xref = len(content)
    content += (
        f"xref\n6 1\n{info_offset:010d} 00000 n \n"
        f"trailer\n<< /Size 7 /Root 1 0 R /Info 6 0 R /Prev {previous} >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    zotero.pdf.write_bytes(content)
    result = api.post(
        f"{PROJECTS}/{project}/zotero/imports", json={"item_key": STANDALONE, "attachment_key": STANDALONE},
    )
    assert result.status_code == 201, result.text
    assert result.json()["version"]["title"] == "Actual Vision-Language Research Title"


def test_zotero_import_deduplicates_bytes_and_preserves_old_version(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}"
    request = {"item_key": ITEM, "attachment_key": ATTACHMENT}
    original_bytes = zotero.pdf.read_bytes()
    first = api.post(f"{base}/zotero/imports", json=request)
    assert first.status_code == 201, first.text
    assert first.json()["created"] is True
    original = first.json()["version"]
    assert original["title"] == ITEM_TITLE
    assert original["sha256"] == hashlib.sha256(original_bytes).hexdigest()
    assert original["zotero_sources"] == [{
        "item_key": ITEM, "attachment_key": ATTACHMENT, "server_id": SERVER_ID,
        "item_version": 12, "attachment_version": 21,
    }]
    assert str(zotero.pdf) not in first.text and "file://" not in first.text
    duplicate = api.post(f"{base}/zotero/imports", json=request)
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json() == {"created": False, "version": original}

    updated_bytes = make_pdf(["Second paper revision."])
    zotero.pdf.write_bytes(updated_bytes)
    zotero.attachment_version = 22
    response = api.post(f"{base}/zotero/imports", json=request)
    assert response.status_code == 201, response.text
    updated = response.json()["version"]
    assert original["id"] != updated["id"]
    assert original["paper_id"] == updated["paper_id"]
    assert updated["sha256"] == hashlib.sha256(updated_bytes).hexdigest()
    assert updated["zotero_sources"][0]["attachment_version"] == 22

    for version, expected in ((original, original_bytes), (updated, updated_bytes)):
        pdf = api.get(f"{base}/versions/{version['id']}/pdf")
        assert pdf.content == expected
    listed = api.get(f"{base}/papers").json()
    assert [version["id"] for version in listed] == [updated["id"], original["id"]]
    assert [version["zotero_sources"][0]["attachment_version"] for version in listed] == [22, 21]


def test_zotero_bibliography_matches_manual_doi_and_imports_missing_fields(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}"
    zotero.item.update({
        "DOI": "https://doi.org/10.1234/ZOTERO", "publicationTitle": "Fixture Proceedings",
        "extra": "arXiv: 2611.12345v3", "abstractNote": "The Zotero-provided abstract.",
    })
    manual = api.post(f"{base}/imports", files={
        "pdf": ("manual.pdf", make_pdf(["Different manually imported PDF."]), "application/pdf"),
        "bibtex": ("main.bib", "@article{fixture, title={Manual title}, doi={10.1234/zotero}}", "text/plain"),
    })
    assert manual.status_code == 201
    record = manual.json()["version"]
    response = api.post(f"{base}/zotero/imports", json={"item_key": ITEM, "attachment_key": ATTACHMENT})
    assert response.status_code == 201, response.text
    imported = response.json()["version"]
    assert imported["paper_id"] == record["paper_id"] and imported["id"] != record["id"]
    assert imported["title"] == "Manual title"
    assert imported["authors"] == ["Min Zhang", "视觉实验室"]
    assert (imported["year"], imported["venue"], imported["doi"], imported["arxiv_id"], imported["abstract"]) == (
        2026, "Fixture Proceedings", "10.1234/zotero", "2611.12345", "The Zotero-provided abstract.",
    )


def test_zotero_rejects_disagreeing_arxiv_doi_and_explicit_reference(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}"
    zotero.item.update({"DOI": "10.48550/arXiv.2611.12345", "extra": "arXiv: 2611.12346v2"})
    response = api.post(f"{base}/zotero/imports", json={"item_key": ITEM, "attachment_key": ATTACHMENT})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "zotero_bibliography_invalid"
    assert api.get(f"{base}/papers").json() == []
    assert all("/file/view/url" not in request.url.path for request in zotero.requests)


def test_zotero_arxiv_archive_id_matches_manual_record_without_a_doi(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}"
    zotero.item.update({"itemType": "preprint", "archive": "arXiv", "archiveID": "2611.12345v3"})
    manual = api.post(f"{base}/imports", files={
        "pdf": ("manual.pdf", make_pdf(["Different preprint revision."]), "application/pdf"),
        "bibtex": ("preprint.bib", "@misc{test, title={Preprint}, archivePrefix={arXiv}, eprint={2611.12345}}", "text/plain"),
    })
    assert manual.status_code == 201
    imported = api.post(f"{base}/zotero/imports", json={"item_key": ITEM, "attachment_key": ATTACHMENT})
    assert imported.status_code == 201, imported.text
    version = imported.json()["version"]
    assert version["paper_id"] == manual.json()["version"]["paper_id"] and version["arxiv_id"] == "2611.12345"


def test_zotero_filters_nonpapers_and_preserves_upstream_cursor(zotero_workbench) -> None:
    api, project, _zotero = zotero_workbench
    base = f"{PROJECTS}/{project}/zotero/items"
    first = api.get(base, params={"q": "mixed", "start": 0, "limit": 4})
    assert first.status_code == 200, first.text
    assert first.json() == {"items": [], "next_start": 4}
    next_page = api.get(base, params={"q": "mixed", "start": first.json()["next_start"], "limit": 4})
    assert next_page.status_code == 200, next_page.text
    assert [item["key"] for item in next_page.json()["items"]] == [ITEM]
    assert next_page.json()["next_start"] is None


def test_zotero_wrong_parent_and_disabled_api_do_not_import(zotero_workbench) -> None:
    api, project, zotero = zotero_workbench
    base = f"{PROJECTS}/{project}"
    rejected = api.post(f"{base}/zotero/imports", json={"item_key": ITEM, "attachment_key": FOREIGN_ATTACHMENT})
    assert rejected.status_code == 404, rejected.text
    assert rejected.json()["detail"]["code"] == "zotero_attachment_not_found"
    assert all("/file/view/url" not in request.url.path for request in zotero.requests)
    assert api.get(f"{base}/papers").json() == []

    zotero.disabled = True
    unavailable = api.get(f"{base}/zotero/items")
    assert unavailable.status_code == 503, unavailable.text
    assert unavailable.json()["detail"]["code"] == "zotero_disabled"
    assert str(zotero.pdf) not in unavailable.text
