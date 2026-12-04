from __future__ import annotations

import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

import bibtexparser
import pdfplumber
from pdfminer.pdfexceptions import PDFException, PSException
from pdfplumber.page import Page
from pdfplumber.utils import cluster_objects, extract_text
from pdfplumber.utils.exceptions import PdfminerException

from .bibliography import arxiv_reference, normalized_doi, normalized_source_url, publication_year

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_BIBTEX_BYTES = 256 * 1024
MAX_PDF_PAGES = 300
_GLYPH_OVERLAP_TOLERANCE = 0.5
_WORD_SPACING_TOLERANCE = 1.5
_GUTTER_HALF_WIDTH = 3
_MIN_COLUMN_ROW_CHARACTERS = 22
_MIN_PAIRED_ROWS = 12


@dataclass(frozen=True)
class PaperMetadata:
    title: str
    identity: str
    bibtex_key: str | None = None
    source_url: str | None = None
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    abstract: str | None = None


def _bibtex_authors(value: str) -> list[str]:
    authors = []
    depth = 0
    start = 0
    for match in re.finditer(r"(?<!\\)[{}]|\s+and\s+", value, re.I):
        if match.group() == "{":
            depth += 1
        elif match.group() == "}":
            depth -= 1
        elif depth == 0:
            authors.append(value[start:match.start()])
            start = match.end()
    authors.append(value[start:])
    return [name for author in authors if (name := " ".join(author.strip().strip("{}").split()))]


def read_metadata(
    filename: str, sha256: str, bibtex: bytes | None, entry_key: str | None
) -> PaperMetadata:
    if bibtex is None:
        if entry_key is not None:
            raise ValueError("Upload a BibTeX file to select an entry.")
        return PaperMetadata(Path(filename).stem or "Untitled paper", f"pdf:{sha256}")

    library = bibtexparser.parse_string(bibtex.decode("utf-8-sig"))
    if entry_key is None and len(library.entries) != 1:
        raise ValueError("Provide bibtex_key when the file has multiple entries.")
    entries = [entry for entry in library.entries if entry_key is None or entry.key == entry_key]
    if len(entries) != 1:
        raise ValueError("The BibTeX entry could not be uniquely identified.")

    entry = entries[0]
    fields = {field.key.lower(): field.value.strip() for field in entry.fields}
    title = re.sub(r"(?<!\\)[{}]", "", fields.get("title", "")).strip()
    if not title:
        raise ValueError("The selected BibTeX entry needs a title.")

    url = normalized_source_url(fields.get("url"))
    doi = normalized_doi(fields.get("doi")) or normalized_doi(url)
    archive = fields.get("archiveprefix", fields.get("eprinttype", "")).casefold()
    eprint = fields.get("eprint") if archive == "arxiv" else None
    arxiv_id = arxiv_reference(doi, url, eprint)
    return PaperMetadata(
        title, f"bibtex:{entry.key}:{title.casefold()}", entry.key, url,
        authors=_bibtex_authors(fields.get("author", "")),
        year=publication_year(fields.get("year") or fields.get("date")),
        venue=fields.get("journal") or fields.get("journaltitle") or fields.get("booktitle"),
        doi=doi, arxiv_id=arxiv_id, abstract=fields.get("abstract") or None,
    )


def extract_pages(pdf_bytes: bytes) -> list[str]:
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("Upload a PDF file.")
    try:
        with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise ValueError(f"PDFs may contain up to {MAX_PDF_PAGES} pages.")
            pages = []
            for page in pdf.pages:
                pages.append(_extract_page_text(page))
                page.close()
    except (PDFException, PSException, PdfminerException) as error:
        raise ValueError("This PDF could not be parsed.") from error
    if not any(page.strip() for page in pages):
        raise ValueError("This PDF has no extractable text.")
    return pages


def _extract_page_text(page: Page) -> str:
    # Some publishers synthesize bold with repeated glyphs in different PDF fonts.
    clean = page.dedupe_chars(tolerance=_GLYPH_OVERLAP_TOLERANCE, extra_attrs=())
    # Tight word spacing is common in camera-ready PDFs.
    columns = _prose_columns(clean)
    if columns is None:
        return clean.extract_text(x_tolerance=_WORD_SPACING_TOLERANCE) or ""
    return "\n".join(
        text for chars in columns
        if (text := extract_text(chars, x_tolerance=_WORD_SPACING_TOLERANCE))
    )


def _prose_columns(page: Page) -> list[list[dict]] | None:
    """Split pages with a clear central gutter and overlapping prose columns."""
    center = (page.bbox[0] + page.bbox[2]) / 2
    if any(box["x0"] < center - 15 and box["x1"] > center + 15
           for box in [*page.images, *page.horizontal_edges]):
        return None

    rows = cluster_objects([char for char in page.chars if char["upright"]], "doctop", 3)
    left = []
    right = []
    footer = []
    header_has_full_width_row = False
    left_prose_rows = right_prose_rows = paired_rows = 0
    body_start = 0
    for index, row in enumerate(rows):
        left_row, right_row, gutter = [], [], []
        for char in row:
            if char["x1"] <= center - _GUTTER_HALF_WIDTH:
                left_row.append(char)
            elif char["x0"] >= center + _GUTTER_HALF_WIDTH:
                right_row.append(char)
            elif char["text"].strip():
                gutter.append(char)
        left_prose = sum(bool(char["text"].strip()) for char in left_row) >= _MIN_COLUMN_ROW_CHARACTERS
        right_prose = sum(bool(char["text"].strip()) for char in right_row) >= _MIN_COLUMN_ROW_CHARACTERS
        if gutter:
            top = min(char["top"] for char in gutter)
            if top < page.bbox[1] + page.height * 0.27:
                # A title and author block can span the gutter above a two-column body.
                body_start = index + 1
                header_has_full_width_row |= left_prose and right_prose
                left.clear()
                right.clear()
                left_prose_rows = right_prose_rows = paired_rows = 0
                continue
            if (top >= page.bbox[3] - page.height * 0.09 and not left_row and not right_row
                    and all(char["text"].isdigit() for char in gutter)):
                footer.extend(gutter)
                continue
            return None
        left_prose_rows += left_prose
        right_prose_rows += right_prose
        paired_rows += left_prose and right_prose
        left.extend(left_row)
        right.extend(right_row)
    if body_start and not header_has_full_width_row:
        return None
    # On a title page a chart can occupy one side of otherwise independent columns.
    title_page_columns = (header_has_full_width_row and paired_rows >= 6
                          and min(left_prose_rows, right_prose_rows) >= _MIN_PAIRED_ROWS)
    if paired_rows < _MIN_PAIRED_ROWS and not title_page_columns:
        return None
    header = [char for row in rows[:body_start] for char in row]
    rotated = [char for char in page.chars if not char["upright"]]
    return [header, left, right, rotated, footer]
