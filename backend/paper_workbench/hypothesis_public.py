"""Retrieve dated arXiv evidence from user-provided public search keywords."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from io import BytesIO
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
import pdfplumber
from pdfminer.pdfexceptions import PDFException, PSException
from pdfplumber.utils.exceptions import PdfminerException

from .bibliography import normalized_arxiv, normalized_doi
from .contracts import normalize_text
from .ingest import _extract_page_text
from .rag_retrieval import RagRetriever

_ARXIV = "https://arxiv.org"
_API = "https://export.arxiv.org/api/query"
_ATOM = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_REQUEST_TIMEOUT = httpx.Timeout(12, connect=5)
_SEARCH_LOCK = Lock()
_SEARCH_INTERVAL = 3
_search_after = 0.0
_RESULT_LIMIT = 12
_FULL_TEXT_LIMIT = 2
_PDF_PAGE_LIMIT = 12
_MAX_FEED_BYTES = 1_000_000
_MAX_PDF_BYTES = 8_000_000
_QUERY_IGNORED = {"a", "an", "and", "andnot", "for", "in", "of", "on", "or", "the", "to"}


class PublicSearchUnavailable(RuntimeError):
    """The public index did not return a usable search response."""


def _terms(query: str) -> list[str]:
    words = re.findall(r"[^\W_]+", query.casefold())
    return list(dict.fromkeys(word for word in words if word not in _QUERY_IGNORED and len(word) > 1))[:8]


def _get(client: httpx.Client, url: str, byte_limit: int, *, params: dict | None = None) -> bytes:
    # Construct a clean request because the Worker client also handles internal services.
    request = httpx.Request(
        "GET", url, params=params, headers={"User-Agent": "Paper-Workbench/1.0"},
        extensions={"timeout": _REQUEST_TIMEOUT.as_dict()},
    )
    response = client.send(request, stream=True, auth=None, follow_redirects=False)
    try:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=65_536):
            body.extend(chunk)
            if len(body) > byte_limit:
                raise ValueError("Public response exceeds the retrieval byte limit.")
        return bytes(body)
    finally:
        response.close()


def _query_feed(client: httpx.Client, words: list[str], recent: bool, limit: int) -> ElementTree.Element:
    global _search_after
    params = {
        "search_query": " AND ".join(f'all:"{word}"' for word in words),
        "sortBy": "submittedDate" if recent else "relevance",
        "sortOrder": "descending",
        "max_results": limit,
    }
    # arXiv legacy API terms require one connection with requests at least three seconds apart.
    try:
        with _SEARCH_LOCK:
            if (wait := _search_after - monotonic()) > 0:
                sleep(wait)
            try:
                feed = _get(client, _API, _MAX_FEED_BYTES, params=params)
            finally:
                _search_after = monotonic() + _SEARCH_INTERVAL
        if b"<!DOCTYPE" in feed or b"<!ENTITY" in feed:
            raise ValueError("Unexpected XML declarations.")
        document = ElementTree.fromstring(feed)
        if document.tag != f"{{{_ATOM['atom']}}}feed":
            raise ValueError("Expected an Atom feed.")
        if any("/api/errors" in _text(item, "atom:id") for item in document.findall("atom:entry", _ATOM)):
            raise ValueError("arXiv returned an Atom error.")
        return document
    except (httpx.HTTPError, ValueError, ElementTree.ParseError) as error:
        raise PublicSearchUnavailable("arxiv_search_unavailable") from error


def _text(entry: ElementTree.Element, field: str) -> str:
    return normalize_text(entry.findtext(field, default="", namespaces=_ATOM))


def _date(entry: ElementTree.Element, field: str) -> str | None:
    try:
        return datetime.fromisoformat(_text(entry, field)).date().isoformat()
    except ValueError:
        return None


def _paper(entry: ElementTree.Element) -> dict | None:
    raw_id = _text(entry, "atom:id")
    title = _text(entry, "atom:title")
    if not title or not re.match(r"https?://(?:www\.|export\.)?arxiv\.org/abs/", raw_id):
        return None
    if (arxiv_id := normalized_arxiv(raw_id)) is None:
        return None
    reported_id = urlsplit(raw_id).path.removeprefix("/abs/")
    suffix = re.search(r"v[0-9]+$", reported_id)
    version = arxiv_id + suffix.group() if suffix else arxiv_id
    return {
        "title": title,
        "source_url": f"{_ARXIV}/abs/{version}",
        "pdf_url": f"{_ARXIV}/pdf/{version}",
        "published": _date(entry, "atom:published"),
        "updated": _date(entry, "atom:updated"),
        "doi": normalized_doi(_text(entry, "arxiv:doi")),
        "arxiv_id": arxiv_id,
        "version": version,
        "paper_id": f"arxiv:{arxiv_id}",
        "provider": "arxiv",
        "evidence_level": "abstract",
        "locator": "Abstract",
        "page": None,
        "quote": _text(entry, "atom:summary")[:1_200],
    }


def _best_pdf_window(client: httpx.Client, paper: dict, words: list[str]) -> tuple[int, str] | None:
    # Only read a small front section. Prefer a page with several distinct query terms.
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, words)) + r")(?!\w)", re.I)
    try:
        pdf_bytes = _get(client, paper["pdf_url"], _MAX_PDF_BYTES)
        if not pdf_bytes.startswith(b"%PDF-"):
            return None
        best = None
        with pdfplumber.open(BytesIO(pdf_bytes), pages=range(1, _PDF_PAGE_LIMIT + 1)) as pdf:
            for page in pdf.pages:
                text = normalize_text(_extract_page_text(page))
                terms = pattern.findall(text.casefold())
                score = (len(set(terms)), min(len(terms), 12), page.page_number > 1)
                if terms and (best is None or score > best[0]):
                    quote = RagRetriever._quote(text, "", " ".join(words))
                    if len(quote) >= 24:
                        best = score, page.page_number, quote
                page.close()
    except (httpx.HTTPError, ValueError, OSError, PDFException, PSException, PdfminerException):
        return None
    return (best[1], best[2]) if best else None


def search_public_papers(
    client: httpx.Client, query: str, *, recent: bool = False, limit: int = 6,
) -> list[dict]:
    """Search by public keywords and retain short, version-linked evidence."""
    if not 1 <= limit <= _RESULT_LIMIT:
        raise ValueError("Public search result limit must be between 1 and 12.")
    if not (words := _terms(query)):
        return []
    feed = _query_feed(client, words, recent, limit)
    papers = {}
    for entry in feed.findall("atom:entry", _ATOM):
        if (paper := _paper(entry)) is not None:
            papers.setdefault(paper["arxiv_id"], paper)
        if len(papers) == limit:
            break

    matches = []
    for position, paper in enumerate(papers.values()):
        if position < _FULL_TEXT_LIMIT and (found := _best_pdf_window(client, paper, words)):
            page, quote = found
            paper.update(page=page, quote=quote, evidence_level="full_text",
                         locator=f"PDF p. {page}", source_url=f"{paper['pdf_url']}#page={page}")
        if paper["quote"]:
            identity = f"{paper['version']}\n{paper['locator']}\n{paper['quote']}".encode()
            paper["id"] = f"P{hashlib.sha256(identity).hexdigest()[:12]}"
            matches.append(paper)
    return matches
