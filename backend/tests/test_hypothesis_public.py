from xml.sax.saxutils import escape

import httpx
import pytest

from paper_workbench import hypothesis_public
from paper_workbench.hypothesis_public import PublicSearchUnavailable, search_public_papers
from test_workbench import make_pdf


def feed(*items):
    entries = "".join(
        f"""<entry>
          <id>{escape(url)}</id><title>{escape(title)}</title><summary>{escape(summary)}</summary>
          <published>2026-10-12T12:00:00Z</published><updated>2026-11-13T12:00:00Z</updated>
          <arxiv:doi>10.1234/work</arxiv:doi>
          <link href="http://127.0.0.1:3232/vulnerable" type="application/pdf"/>
        </entry>"""
        for url, title, summary in items
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">{entries}</feed>'


@pytest.fixture(autouse=True)
def provider_clock(monkeypatch):
    monkeypatch.setattr(hypothesis_public, "_SEARCH_INTERVAL", 0)
    monkeypatch.setattr(hypothesis_public, "_search_after", 0)


def test_recent_results_use_only_public_terms_and_link_versioned_pdf_pages():
    content = "The proposed graph pruning mechanism preserves the structural relations in the retained graph."
    catalog = feed(
        ("http://arxiv.org/abs/2610.12345v2", "Pruning graph structure", "Publication abstract text."),
        ("https://arxiv.org/abs/2610.12345v1", "Old version", "This entry is a duplicate."),
        ("http://127.0.0.1/abs/2610.00001v1", "Foreign URL", "This entry is outside arXiv."),
        ("https://arxiv.org/abs/2610.14523v1", "Graph simplification problems", "A short abstract about graph pruning."),
    )
    requested = []

    def handler(request):
        requested.append(request.url)
        assert "Authorization" not in request.headers
        assert "Cookie" not in request.headers
        if request.url.host == "export.arxiv.org":
            assert request.url.path == "/api/query"
            assert request.url.params["search_query"] == 'all:"graph" AND all:"pruning"'
            assert request.url.params["sortBy"] == "submittedDate"
            return httpx.Response(200, text=catalog)
        if request.url.path == "/pdf/2610.12345v2":
            return httpx.Response(200, content=make_pdf(["A short introduction."], [content]))
        if request.url.path == "/pdf/2610.14523v1":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:3232/redirect"})
        pytest.fail(f"Unexpected request {request.url}.")

    with httpx.Client(transport=httpx.MockTransport(handler), auth=("internal", "private"),
                      cookies={"internal": "private"}, follow_redirects=True) as client:
        first, second = search_public_papers(client, 'graph AND pruning! "GRAPH"', recent=True)
    assert first["quote"] == content
    assert first["source_url"] == "https://arxiv.org/pdf/2610.12345v2#page=2"
    assert first["version"] == "2610.12345v2"
    assert first["locator"] == "PDF p. 2"
    assert first["published"] == "2026-10-12"
    assert first["updated"] == "2026-11-13"
    assert first["evidence_level"] == "full_text"
    assert second["evidence_level"] == "abstract"
    assert second["source_url"] == "https://arxiv.org/abs/2610.14523v1"
    assert second["page"] is None
    assert len(requested) == 3


@pytest.mark.parametrize("status,data", [
    (429, "Rate limited"),
    (200, "<unexpected/>"),
    (200, feed(("http://arxiv.org/api/errors#invalid_search_query", "Error", "Bad search"))),
    (200, "<!DOCTYPE feed><feed xmlns='http://www.w3.org/2005/Atom'/>"),
])
def test_provider_failures_remain_distinct_from_zero_hits(status, data):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, text=data))) as client:
        with pytest.raises(PublicSearchUnavailable, match="arxiv_search_unavailable"):
            search_public_papers(client, "sensor placement")


def test_search_paces_arxiv_api_and_preserves_valid_empty_results(monkeypatch):
    clock = 0
    requests = []

    def sleep(delay):
        nonlocal clock
        clock += delay

    def handler(request):
        requests.append(clock)
        assert request.url.params["sortBy"] == "relevance"
        return httpx.Response(200, text=feed())

    monkeypatch.setattr(hypothesis_public, "sleep", sleep)
    monkeypatch.setattr(hypothesis_public, "monotonic", lambda: clock)
    monkeypatch.setattr(hypothesis_public, "_SEARCH_INTERVAL", 3)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert not search_public_papers(client, "and or !!!")
        assert not search_public_papers(client, "sensor placement")
        assert not search_public_papers(client, "network design")
    assert requests == [0, 3]
