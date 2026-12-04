from __future__ import annotations

import re
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx
import pdfplumber
from pdfminer.pdfexceptions import PDFException, PSException
from pdfplumber.utils.exceptions import PdfminerException

from .bibliography import arxiv_reference, normalized_doi, normalized_source_url, publication_year
from .ingest import MAX_PDF_BYTES, PaperMetadata

LOCAL_API = "http://127.0.0.1:23119"
ITEMS = "/api/users/0/items"
COLLECTIONS = "/api/users/0/collections"
ITEM_KEY_PATTERN = r"^[2-9A-NP-Z]{8}$"
NON_BIBLIOGRAPHIC_TYPES = {"attachment", "note", "annotation"}


class ZoteroError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


class ZoteroClient:
    def __init__(self, client: httpx.Client):
        self.client = client

    def collections(self) -> list[dict]:
        return self._collection_tree()[0]

    def _collection_tree(self, *, require_server: bool = False) -> tuple[list[dict], str | None]:
        result = []
        start = 0
        server_id = None
        while True:
            response = self._get(COLLECTIONS, params={"format": "json", "start": start, "limit": 100})
            if require_server:
                current_server = response.headers.get("Zotero-Server-ID")
                if not current_server:
                    raise ZoteroError(502, "zotero_version", "PDF provenance requires Zotero Desktop 10 or later.")
                self._check_server(response, server_id)
                server_id = current_server
            collections = self._json(response, list)
            try:
                for entry in collections:
                    data = entry["data"]
                    result.append({
                        "key": entry["key"], "name": data["name"],
                        "parent_key": data.get("parentCollection") or None,
                    })
                start += len(collections)
                if not collections or start >= int(response.headers.get("Total-Results", start)):
                    return result, server_id
            except (TypeError, KeyError, ValueError, AttributeError) as error:
                raise self._invalid_response() from error

    def list_items(self, query: str, start: int, limit: int, collection_key: str | None = None) -> dict:
        return self._list_items(query, start, limit, collection_key)

    def _list_items(
        self, query: str, start: int, limit: int, collection_key: str | None, *, server_id: str | None = None,
    ) -> dict:
        path = f"{COLLECTIONS}/{collection_key}/items/top" if collection_key else f"{ITEMS}/top"
        response = self._get(path, params={
            "format": "json", "qmode": "titleCreatorYear",
            "start": start, "limit": limit, **({"q": query} if query else {}),
        })
        self._check_server(response, server_id)
        items = self._json(response, list)
        try:
            next_start = start + len(items)
            total = int(response.headers.get("Total-Results", next_start))
            return {
                "items": [
                    self._summary(item, include_version=server_id is not None) for item in items
                    if not item["data"].get("parentItem")
                    and (item["data"]["itemType"] not in NON_BIBLIOGRAPHIC_TYPES
                         or (collection_key is not None and self._is_pdf(item["data"], None)))
                ],
                "next_start": next_start if items and next_start < total else None,
            }
        except (TypeError, KeyError, ValueError, AttributeError) as error:
            raise self._invalid_response() from error

    def attachments(self, item_key: str) -> list[dict]:
        attachments = self._attachments(item_key)
        if attachments:
            return attachments
        response = self._get(f"{ITEMS}/{item_key}", params={"format": "json"})
        item = self._json(response, dict)
        try:
            data = item["data"]
            if item["key"] == item_key and self._is_pdf(data, None):
                return [self._attachment_summary(item, data)]
            return []
        except (TypeError, KeyError, ValueError, AttributeError) as error:
            raise self._invalid_response() from error

    def _attachments(self, item_key: str, *, server_id: str | None = None) -> list[dict]:
        attachments = []
        start = 0
        while True:
            response = self._get(f"{ITEMS}/{item_key}/children", params={
                "format": "json", "itemType": "attachment", "start": start, "limit": 100,
            })
            self._check_server(response, server_id)
            items = self._json(response, list)
            try:
                for item in items:
                    data = item["data"]
                    if self._is_pdf(data, item_key):
                        attachment = self._attachment_summary(item, data)
                        if server_id is not None:
                            attachment["version"] = int(item["version"])
                        attachments.append(attachment)
                start += len(items)
                if not items or start >= int(response.headers.get("Total-Results", start)):
                    return attachments
            except (TypeError, KeyError, ValueError, AttributeError) as error:
                raise self._invalid_response() from error

    def collection_preview(
        self, collection_key: str, recursive: bool, imported_sources: set[tuple[str, str, str, int, int]],
    ) -> dict:
        collections, server_id = self._collection_tree(require_server=True)
        if not any(collection["key"] == collection_key for collection in collections):
            raise ZoteroError(404, "zotero_collection_not_found", "The Zotero collection is unavailable.")

        selected = [collection_key]
        if recursive:
            children = defaultdict(list)
            for collection in collections:
                children[collection["parent_key"]].append(collection["key"])
            seen = {collection_key}
            for key in selected:
                for child in children[key]:
                    if child not in seen:
                        selected.append(child)
                        seen.add(child)

        unique_items: dict[str, dict] = {}
        for key in selected:
            start = 0
            while start is not None:
                page = self._list_items("", start, 50, key, server_id=server_id)
                start = page["next_start"]
                for item in page["items"]:
                    record = unique_items.setdefault(item["key"], {**item, "collection_keys": []})
                    if item["version"] > record["version"]:
                        record.update(item)
                    if key not in record["collection_keys"]:
                        record["collection_keys"].append(key)

        for item in unique_items.values():
            version = item.pop("version")
            try:
                if item["item_type"] == "attachment":
                    attachments = [{
                        "key": item["key"], "title": item["title"], "filename": item.pop("filename"),
                        "version": version,
                    }]
                else:
                    attachments = self._attachments(item["key"], server_id=server_id)
            except ZoteroError as error:
                if error.code not in {"zotero_not_found", "zotero_response"}:
                    raise
                item.update(attachments=[], status="unavailable", error={"code": error.code, "message": str(error)})
                continue

            for attachment in attachments:
                attachment_version = attachment.pop("version")
                source = (server_id, item["key"], attachment["key"], version, attachment_version)
                attachment["status"] = "imported" if source in imported_sources else "ready"
            if not attachments:
                status = "missing_pdf"
            elif any(attachment["status"] == "ready" for attachment in attachments):
                status = "ready"
            else:
                status = "imported"
            item.update(attachments=attachments, status=status)
        return {"collection_key": collection_key, "collection_keys": selected, "items": list(unique_items.values())}

    def read_attachment(self, item_key: str, attachment_key: str) -> tuple[bytes, PaperMetadata, dict]:
        response = self._get(f"{ITEMS}/{item_key}", params={"format": "json"})
        item = self._json(response, dict)
        server_id = response.headers.get("Zotero-Server-ID")
        if not server_id:
            raise ZoteroError(502, "zotero_version", "PDF provenance requires Zotero Desktop 10 or later.")

        attachment_response = response if item_key == attachment_key else self._get(
            f"{ITEMS}/{attachment_key}", params={"format": "json"},
        )
        self._check_server(attachment_response, server_id)
        attachment = self._json(attachment_response, dict)
        try:
            data = item["data"]
            standalone = item_key == attachment_key and self._is_pdf(data, None)
            child_attachment = (
                not data.get("parentItem") and data.get("itemType") not in NON_BIBLIOGRAPHIC_TYPES
                and self._is_pdf(attachment["data"], item_key)
            )
            if item["key"] != item_key or attachment["key"] != attachment_key or not (standalone or child_attachment):
                raise ZoteroError(404, "zotero_attachment_not_found", "The PDF is not attached to that Zotero item.")
            source = {
                "server_id": server_id, "item_key": item_key, "attachment_key": attachment_key,
                "item_version": int(item["version"]), "attachment_version": int(attachment["version"]),
            }
            if standalone:
                pdf = self._attachment_pdf(attachment_key, server_id)
                return pdf, self._standalone_metadata(data, pdf, server_id, item_key), source
            url = normalized_source_url(data.get("url"))
            doi = normalized_doi(data.get("DOI")) or normalized_doi(url)
            arxiv_extra = [line for line in (data.get("extra") or "").splitlines()
                           if line.strip().casefold().startswith("arxiv:")]
            archive_id = data.get("archiveID") if (data.get("archive") or "").strip().casefold() == "arxiv" else None
            try:
                arxiv_id = arxiv_reference(doi, url, archive_id, *arxiv_extra)
            except ValueError as error:
                raise ZoteroError(422, "zotero_bibliography_invalid", str(error)) from error
            metadata = PaperMetadata(
                data.get("title") or "Untitled paper",
                f"zotero:{server_id}:{item_key}",
                source_url=url,
                authors=[
                    name for creator in data.get("creators", []) if creator.get("creatorType") == "author"
                    and (name := " ".join((creator.get("name") or " ".join(filter(None, [
                        creator.get("firstName"), creator.get("lastName"),
                    ]))).split()))
                ],
                year=publication_year(data.get("date")),
                venue=data.get("publicationTitle") or data.get("proceedingsTitle") or data.get("bookTitle") or None,
                doi=doi, arxiv_id=arxiv_id, abstract=data.get("abstractNote") or None,
            )
        except (TypeError, KeyError, ValueError, AttributeError) as error:
            raise self._invalid_response() from error
        return self._attachment_pdf(attachment_key, server_id), metadata, source

    def _attachment_pdf(self, attachment_key: str, server_id: str) -> bytes:
        response = self._get(f"{ITEMS}/{attachment_key}/file/view/url")
        self._check_server(response, server_id)
        return self._read_pdf(response.text)

    @staticmethod
    def _standalone_metadata(data: dict, content: bytes, server_id: str, item_key: str) -> PaperMetadata:
        embedded_title = ""
        if content.startswith(b"%PDF-"):
            try:
                with pdfplumber.open(BytesIO(content)) as pdf:
                    title = pdf.metadata.get("Title")
                    if isinstance(title, str):
                        embedded_title = " ".join(title.split())
            except (PDFException, PSException, PdfminerException):
                pass
        # Attachment URLs can reference supplements, so do not treat them as bibliographic IDs.
        title = embedded_title or ZoteroClient._standalone_title(data)
        return PaperMetadata(title, f"zotero:{server_id}:{item_key}", source_url=normalized_source_url(data.get("url")))

    @staticmethod
    def _check_server(response: httpx.Response, server_id: str | None) -> None:
        if server_id is not None and response.headers.get("Zotero-Server-ID") != server_id:
            raise ZoteroError(502, "zotero_library_changed", "The Zotero library changed during the request. Retry.")

    def _get(self, path: str, *, params: dict | None = None) -> httpx.Response:
        try:
            response = self.client.get(path, params=params, headers={"Zotero-API-Version": "3"})
        except httpx.RequestError as error:
            raise ZoteroError(503, "zotero_unreachable", "Open Zotero Desktop on the same computer as the workbench.") from error
        if response.status_code == 403:
            raise ZoteroError(503, "zotero_disabled", "Enable the local API in Zotero Settings → Advanced.")
        if response.status_code == 404:
            raise ZoteroError(404, "zotero_not_found", "The item or its local attachment is unavailable in Zotero.")
        if response.status_code != 200:
            raise self._invalid_response()
        return response

    @staticmethod
    def _json(response: httpx.Response, kind: type) -> dict | list:
        try:
            data = response.json()
        except ValueError as error:
            raise ZoteroClient._invalid_response() from error
        if not isinstance(data, kind):
            raise ZoteroClient._invalid_response()
        return data

    @staticmethod
    def _summary(item: dict, *, include_version: bool = False) -> dict:
        data = item["data"]
        year = re.search(r"(?<!\d)(?:1\d{3}|20\d{2}|21\d{2})(?!\d)", data.get("date") or "")
        creators = []
        for creator in data.get("creators") or []:
            name = creator.get("name") or " ".join(
                creator[field] for field in ("firstName", "lastName") if creator.get(field)
            )
            if name:
                creators.append(name)
        result = {
            "key": item["key"], "title": (ZoteroClient._standalone_title(data) if data["itemType"] == "attachment"
                                          else data.get("title") or "Untitled paper"), "item_type": data["itemType"],
            "creators": creators, "year": year[0] if year else None,
        }
        if include_version:
            result["version"] = int(item["version"])
            if data["itemType"] == "attachment":
                result["filename"] = data.get("filename") or None
        return result

    @staticmethod
    def _standalone_title(data: dict) -> str:
        title = (data.get("title") or "").strip()
        if title and title.casefold() not in {"pdf", "full text pdf", "attachment"}:
            return title
        return Path(data.get("filename") or "").stem or "Untitled PDF"

    @staticmethod
    def _attachment_summary(item: dict, data: dict) -> dict:
        return {"key": item["key"], "title": data.get("title") or "PDF", "filename": data.get("filename") or None}

    @staticmethod
    def _is_pdf(data: dict, item_key: str | None) -> bool:
        return (
            data.get("itemType") == "attachment" and (data.get("parentItem") or None) == item_key
            and data.get("contentType") == "application/pdf"
            and data.get("linkMode") in {"imported_file", "imported_url", "linked_file"}
        )

    @staticmethod
    def _read_pdf(file_url: str) -> bytes:
        try:
            url = urlsplit(file_url.strip())
            path = Path(url2pathname(url.path))
            if (
                url.scheme != "file" or url.netloc not in {"", "localhost"}
                or url.query or url.fragment or not path.is_absolute()
            ):
                raise ZoteroClient._invalid_response()
            if not path.is_file():
                raise FileNotFoundError
            with path.open("rb") as file:
                content = file.read(MAX_PDF_BYTES + 1)
        except (OSError, ValueError) as error:
            raise ZoteroError(404, "zotero_file_missing", "Open or sync the PDF in Zotero before importing it.") from error
        if len(content) > MAX_PDF_BYTES:
            raise ZoteroError(413, "zotero_file_too_large", "The Zotero PDF exceeds the 50 MiB size limit.")
        return content

    @staticmethod
    def _invalid_response() -> ZoteroError:
        return ZoteroError(502, "zotero_response", "Zotero Desktop returned an unexpected response.")
