from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit


def normalized_doi(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().casefold()
    if re.match(r"^https?://(?:dx\.)?doi\.org/", value):
        value = unquote(urlsplit(value).path.lstrip("/")).casefold()
    else:
        value = re.sub(r"^doi:\s*", "", value)
    return value if re.fullmatch(r"10\.[0-9]{4,9}/[^\s\x00-\x1f\x7f]+", value) else None


def normalized_arxiv(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().casefold()
    if re.match(r"^https?://(?:(?:www|export)\.)?arxiv\.org/(?:abs|pdf|html)/", value):
        value = urlsplit(value).path.split("/", 2)[2].removesuffix(".pdf")
    else:
        value = re.sub(r"^(?:arxiv:\s*|10\.48550/arxiv\.)", "", value)
    match = re.fullmatch(r"([0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[a-z]+)?/[0-9]{7})(?:v[0-9]+)?", value)
    return match.group(1) if match else None


def arxiv_reference(doi: str | None, *values: str | None) -> str | None:
    identifiers = {identifier for value in (doi, *values) if (identifier := normalized_arxiv(value))}
    if len(identifiers) > 1:
        raise ValueError("The DOI and arXiv references identify different arXiv records.")
    return next(iter(identifiers), None)


def publication_year(value: str | None) -> int | None:
    match = re.search(r"\b[1-9][0-9]{3}\b", value or "")
    return int(match.group()) if match else None


def normalized_source_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
        if (parts.scheme in {"https", "http"} and parts.hostname and parts.username is None
                and parts.password is None and not parts.netloc.endswith(":") and port != 0):
            if not re.search(r"\s|\\|[\x00-\x1f\x7f]", value):
                return value
    except ValueError:
        pass
    return None
