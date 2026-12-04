from __future__ import annotations

import asyncio
import sys
from importlib.metadata import PackageNotFoundError, version as distribution_version
from pathlib import Path

import httpx
import pytest
from packaging.version import Version

from paper_workbench.config import Settings
from paper_workbench.contracts import ReviewRequest, RunRequest
from paper_workbench.library_store import LibraryStore
from paper_workbench.reporting import review_report
from paper_workbench.worker import Worker
from test_workbench import make_pdf


def test_stdio_mcp_discovers_and_reads_project_evidence(tmp_path) -> None:
    try:
        if Version(distribution_version("mcp")) < Version("2.3.0"):
            pytest.skip("Requires the mcp project extra")
    except PackageNotFoundError:
        pytest.skip("Requires the mcp project extra")
    from mcp import Client, StdioServerParameters

    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    library = LibraryStore(tmp_path)
    project = library.create_project("Visual token pruning")["id"]
    other = library.create_project("Other project")["id"]
    quote = "Final visual tokens: 64."
    version, _ = library.import_pdf(project, "paper.pdf", make_pdf([quote]), None, None)
    long_page = ["For a large page this line contains many words and it covers the entire width of the synthetic document."] * 43
    long_page[-1] = "Prefill latency was 13 ms in a separate trial."
    long, _ = library.import_pdf(project, "long.pdf", make_pdf(long_page), None, None)
    outside, _ = library.import_pdf(other, "other.pdf", make_pdf(["Final visual tokens: 128."]), None, None)
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Offline worker called a model"))) as http:
        worker = Worker(settings, client=http, library=library)

        def make_report(project_id: str, version_id: str) -> str:
            request = RunRequest(question="Find final tokens", version_ids=[version_id])
            run_id = worker.runs.create(project_id, request, None, "offline-rules-v1")["id"]
            assert worker.once()
            draft = worker.runs.report(project_id, run_id)
            review = ReviewRequest(expected_revision=1)
            confirmed = review_report(library, project_id, draft, review)
            worker.runs.save_review(project_id, run_id, 1, confirmed, "")
            return run_id

        run = make_report(project, version["id"])
        outside_run = make_report(other, outside["id"])

    async def check() -> None:
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "paper_workbench.mcp_server", "--project", project, "--data-dir", str(tmp_path)],
            cwd=Path(__file__).resolve().parents[1],
        )
        async with Client(server, read_timeout_seconds=10) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert set(tools) == {"search_passages", "read_pdf_page", "get_confirmed_report"}
            assert all(tool.annotations.read_only_hint for tool in tools.values())
            assert all("project_id" not in tool.input_schema["properties"] for tool in tools.values())

            search = await client.call_tool("search_passages", {"version_id": version["id"], "query": "final tokens"})
            assert not search.is_error
            assert search.structured_content["matches"][0]["page_index"] == 1

            read = await client.call_tool("read_pdf_page", {"version_id": version["id"], "page": 1})
            assert not read.is_error
            assert read.structured_content["text_windows"] == [quote]
            assert not read.structured_content["partial"]
            assert read.structured_content["pdf_path"].endswith(f"/versions/{version['id']}/pdf#page=1")

            focused = await client.call_tool("read_pdf_page", {"version_id": long["id"], "page": 1, "focus": "prefill"})
            assert not focused.is_error
            windows = focused.structured_content["text_windows"]
            assert any("Prefill latency was 13 ms" in text for text in windows)
            assert sum(map(len, windows)) <= 4050
            assert focused.structured_content["partial"]

            report = await client.call_tool("get_confirmed_report", {"run_id": run, "revision": 2})
            assert not report.is_error
            assert report.structured_content["report"]["review_state"] == "confirmed"
            for tool, arguments in (
                ("search_passages", {"version_id": outside["id"], "query": "final tokens"}),
                ("read_pdf_page", {"version_id": outside["id"], "page": 1}),
                ("read_pdf_page", {"version_id": version["id"], "page": 0}),
                ("get_confirmed_report", {"run_id": run, "revision": 1}),
                ("get_confirmed_report", {"run_id": outside_run, "revision": 2}),
            ):
                result = await client.call_tool(tool, arguments)
                assert result.is_error
                assert result.structured_content is None

    asyncio.run(check())
