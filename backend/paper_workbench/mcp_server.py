from __future__ import annotations

import argparse
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from typing_extensions import TypedDict

from .config import get_settings

from .contracts import normalize_text
from .harness.tools import SearchText, page_windows
from .library_store import LibraryStore
from .run_store import RunStore

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
PositiveInt = Annotated[int, Field(ge=1)]
SearchLimit = Annotated[int, Field(ge=1, le=6)]


class PassageResult(TypedDict):
    version_id: str
    matches: list[dict[str, Any]]


class PageResult(TypedDict):
    version_id: str
    page: int
    text_windows: list[str]
    partial: bool
    pdf_path: str


class ReportResult(TypedDict):
    report: dict[str, Any]


def create_server(library: LibraryStore, project_id: UUID) -> MCPServer:
    project = str(project_id)
    library.check_project(project)
    runs = RunStore(library.db)
    server = MCPServer(
        "Paper Workbench Evidence",
        instructions="Read evidence and confirmed reports from the project selected by the local operator.",
    )

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def search_passages(version_id: UUID, query: SearchText, limit: SearchLimit = 4) -> PassageResult:
        """Search PDF pages by keyword in an exact paper version. Use short terms from the paper."""
        try:
            hits = library.search_passages(project, str(version_id), query, limit)
        except (LookupError, ValueError) as error:
            raise ToolError(str(error)) from None
        return {"version_id": str(version_id), "matches": hits}

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def read_pdf_page(version_id: UUID, page: PositiveInt, focus: SearchText | None = None) -> PageResult:
        """Read a one-based page. Supply focus terms to select relevant windows from long pages."""
        try:
            original = library.read_pdf_page(project, str(version_id), page)
        except LookupError as error:
            raise ToolError(str(error)) from None
        text = normalize_text(original["text"])
        windows = page_windows(text, focus)
        return {
            "version_id": str(version_id),
            "page": page,
            "text_windows": windows,
            "partial": len(windows) != 1 or len(windows[0]) < len(text),
            "pdf_path": f"/api/v1/projects/{project}/versions/{version_id}/pdf#page={page}",
        }

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_confirmed_report(run_id: UUID, revision: PositiveInt) -> ReportResult:
        """Read a confirmed report revision by task ID and revision number."""
        try:
            report = runs.report(project, str(run_id), revision)
        except LookupError as error:
            raise ToolError(str(error)) from None
        if report["review_state"] != "confirmed":
            raise ToolError("Choose a confirmed report revision.")
        return {"report": report}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve read-only evidence for one Paper Workbench project over MCP stdio.")
    parser.add_argument("--project", required=True, type=UUID, help="UUID of the project this process may read.")
    parser.add_argument("--data-dir", type=Path, help="Data directory. Defaults to WORKBENCH_DATA_DIR from settings.")
    args = parser.parse_args()
    data_dir = args.data_dir if args.data_dir is not None else get_settings().workbench_data_dir
    if not (data_dir / "workbench.sqlite").is_file():
        parser.error("No workbench database in the selected data directory.")
    try:
        server = create_server(LibraryStore(data_dir), args.project)
    except LookupError as error:
        parser.error(str(error))
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
