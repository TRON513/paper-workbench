"""Prepare hypothesis inputs and recover page evidence from a frozen corpus."""
from __future__ import annotations

import hashlib
from collections.abc import Sequence

from .contracts import normalize_text
from .library_store import LibraryStore, project_query_terms
from .paper_cards import read_paper_card
from .rag_retrieval import RagRetriever, retrieval_query

_PACKET_FIELDS = (
    "method", "limitations", "ablation", "experimental_setup", "experimental_measurement",
    "contribution", "overview", "problem", "source_excerpt",
)
_FIELD_LIMIT = 4
_QUOTE_LIMIT = 650


def _check_version(library: LibraryStore, project_id: str, item: dict) -> dict:
    version = library.version(project_id, item["version_id"])
    for key in ("sha256", "page_count", "text_revision"):
        if key in item and item[key] != version.get(key):
            raise ValueError("The PDF version or page index changed after this hypothesis run was created.")
    with library.pdf(project_id, item["version_id"]).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != version["sha256"]:
            raise ValueError("The archived PDF does not match the hypothesis run's source hash.")
    return version


def _evidence(project_id: str, version_id: str, title: str, page: int, quote: str) -> dict:
    digest = hashlib.sha256(quote.encode()).hexdigest()[:16]
    return {
        "id": f"{version_id}:{page}:{digest}",
        "version_id": version_id,
        "title": title,
        "page": page,
        "quote": quote,
        "pdf_path": f"/api/v1/projects/{project_id}/versions/{version_id}/pdf#page={page}",
    }


def _card_proof(project_id: str, version_id: str, title: str, source: dict, pages: dict[int, str]) -> dict | None:
    page, quote = source.get("page"), source.get("quote")
    if type(page) is not int or not isinstance(quote, str) or source.get("version_id", version_id) != version_id:
        return None
    quote = normalize_text(quote)
    if not 24 <= len(quote) <= _QUOTE_LIMIT or quote not in pages.get(page, ""):
        return None
    proof = _evidence(project_id, version_id, title, page, quote)
    if source.get("pdf_path", proof["pdf_path"]) != proof["pdf_path"]:
        return None
    return proof


def _packet(library: LibraryStore, project_id: str, item: dict) -> dict:
    version_id = item["version_id"]
    version = _check_version(library, project_id, item)
    title = item.get("title") or version["title"]
    pages = {number: normalize_text(text) for number, text in library.full_text(project_id, version_id)}
    card = item.get("card") or {}
    compatible = (
        card.get("version_id") == version_id
        and card.get("sha256", version["sha256"]) == version["sha256"]
        and card.get("page_count", version["page_count"]) == version["page_count"]
        and card.get("id", item.get("card_id")) == item.get("card_id", card.get("id"))
    )
    card_id = (item.get("card_id") or card.get("id")) if compatible else None
    if not compatible:
        card = read_paper_card(library, project_id, version)
    topics = [
        name for name, source in card.get("topic_evidence", {}).items()
        if _card_proof(project_id, version_id, title, source, pages) is not None
    ]
    packet = {
        "version_id": version_id,
        "title": title,
        "card_id": card_id,
        "page_count": version["page_count"],
        "text_pages": sum(bool(text) for text in pages.values()),
        "fields": {},
        "field_status": {},
        "topics": topics,
        "evidence": [],
    }
    for name in _PACKET_FIELDS:
        if len(packet["fields"]) >= _FIELD_LIMIT:
            break
        for field in card.get("fields", ()):
            if field.get("field") != name or field.get("status") not in ("source_verified", "model_draft"):
                continue
            text = field.get("text")
            sources = field.get("evidence", ())
            if not isinstance(text, str) or not sources:
                continue
            text = normalize_text(text)
            if not 1 <= len(text) <= _QUOTE_LIMIT:
                continue
            proofs = [_card_proof(project_id, version_id, title, source, pages) for source in sources]
            if any(proof is None for proof in proofs):
                continue
            if field["status"] == "source_verified" and not any(text in proof["quote"] for proof in proofs):
                continue
            packet["fields"][name] = text
            packet["field_status"][name] = field["status"]
            for proof in proofs:
                if not any(previous["id"] == proof["id"] for previous in packet["evidence"]):
                    packet["evidence"].append({**proof, "field": name})
            break
    return packet


def build_paper_packets(library: LibraryStore, project_id: str, snapshots: list[dict]) -> list[dict]:
    """Include every selected version, including an explicit empty packet when text is unavailable."""
    library.search_scope(project_id, [item["version_id"] for item in snapshots])
    return [_packet(library, project_id, item) for item in snapshots]


def verify_report_sources(
    library: LibraryStore, project_id: str, snapshots: list[dict], cards: list[dict],
    *, public_sources: Sequence[dict] = (),
) -> None:
    scope = {item["version_id"]: item for item in snapshots}
    public = {item["id"]: item for item in public_sources}
    checked_versions = set()
    pages = {}
    for card in cards:
        for source in card["evidence"]:
            if source.get("source_kind") == "public":
                record = public.get(source["id"])
                if record is None or any(
                    source.get(key) != record.get(key)
                    for key in ("source_kind", "title", "quote", "source_url", "evidence_level", "locator")
                ):
                    raise ValueError("The public citation does not match the evidence retrieved for this run.")
                continue
            version_id, page = source["version_id"], source["page"]
            if version_id not in scope:
                raise ValueError("The final report contains a source outside the frozen scope.")
            if version_id not in checked_versions:
                _check_version(library, project_id, scope[version_id])
                checked_versions.add(version_id)
            if (version_id, page) not in pages:
                row = library.read_pdf_page(project_id, version_id, page)
                pages[(version_id, page)] = normalize_text(row["text"])
            if source["quote"] not in pages[(version_id, page)]:
                raise ValueError("The final report contains an excerpt absent from its original page.")


def lookup_evidence(
    library: LibraryStore, project_id: str, snapshots: list[dict], query: str, *, limit: int = 8,
) -> list[dict]:
    """Search archived pages independently of the proposal's selected evidence."""
    if not 1 <= limit <= 20:
        raise ValueError("Evidence search limit must be between 1 and 20.")
    scoped = {item["version_id"]: item for item in snapshots}
    titles = library.search_scope(project_id, list(scoped))
    query = retrieval_query(query)
    if not project_query_terms(query):
        return []

    # The nearest method's PDF may be ranked below other papers that cite its alias.
    named = [version_id for version_id, title in titles.items() if RagRetriever._names_paper(query, title)]
    hits = [
        hit
        for version_id in named
        for hit in library.search_project_passages(project_id, [version_id], query, 1)
    ]
    hits.extend(library.search_project_passages(project_id, list(scoped), query, 4 * limit))

    evidence, deferred = [], []
    seen_pages: set[tuple[str, int]] = set()
    seen_versions: set[str] = set()
    for hit in hits:
        version_id, page = hit["version_id"], hit["page_index"]
        key = (version_id, page)
        if version_id not in scoped or key in seen_pages:
            continue
        if version_id not in seen_versions:
            _check_version(library, project_id, scoped[version_id])
        row = library.read_pdf_page(project_id, version_id, page)
        original = normalize_text(row["text"])
        candidate = RagRetriever._quote(original, hit.get("quote", ""), query)
        if len(candidate) < 24 or candidate not in original:
            continue
        title = scoped[version_id].get("title") or titles[version_id]
        proof = _evidence(project_id, version_id, title, page, candidate)
        (deferred if version_id in seen_versions else evidence).append(proof)
        seen_pages.add(key)
        seen_versions.add(version_id)
        if len(evidence) == limit:
            break
    return (evidence + deferred)[:limit]
