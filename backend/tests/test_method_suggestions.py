import httpx

from paper_workbench.worker import Worker
from test_deep_research import forbid_external_request, start_research
from test_workbench import PROJECTS, create_project, import_pdf, make_pdf, workbench


def test_suggestions_require_selected_evidence_from_latest_project_versions(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Method candidates")
    other = create_project(api, "Another library")
    path = f"{PROJECTS}/{project}/method-tree-suggestions"
    bibtex = "@article{signal, title={Signal pruning}, doi={10.1234/signal}}"
    source = import_pdf(api, project, "signal.pdf", make_pdf([
        "2 Method", "We propose a strategy that prunes visual tokens using attention scores after layer 2.",
    ]), bibtex)
    unread = import_pdf(api, project, "unread.pdf", make_pdf(["Some undigested method."]))
    assert api.get(path).json()["no_card_paper_ids"] == api.get(path).json()["unclassified_paper_ids"]
    assert start_research(api, project, version_ids=[source["id"]]).status_code == 202

    with httpx.Client(transport=httpx.MockTransport(forbid_external_request)) as client:
        worker = Worker(settings, client=client, parallelism=1)
        try:
            assert worker.once()
        finally:
            worker.close()

    preview = api.get(path).json()
    assert preview["paper_count"] == 2 and preview["card_count"] == preview["classified_count"] == 1
    assert preview["unclassified_paper_ids"] == preview["no_card_paper_ids"] == [unread["paper_id"]]
    candidates = preview["assignments"]
    assert len(candidates) >= 2
    accepted = candidates[0]
    assert accepted["evidence"]["page"] == 1
    assert api.get(f"{PROJECTS}/{project}/method-tree").json()["nodes"] == []
    assert api.post(f"{PROJECTS}/{other}/method-tree-suggestions", json={"assignment_ids": [accepted["id"]]}).status_code == 409
    applied = api.post(path, json={"assignment_ids": [accepted["id"]]})
    assert applied.status_code == 200, applied.text
    assert len(applied.json()["nodes"]) == len(accepted["path"])
    leaf, = [node for node in applied.json()["nodes"] if node["paper_ids"]]
    assert leaf["name"] == accepted["path"][-1] and leaf["paper_ids"] == [source["paper_id"]]
    assert api.post(path, json={"assignment_ids": [accepted["id"]]}).json() == applied.json()
    after_apply = api.get(path).json()
    assert after_apply["skipped_count"] == 1
    assert accepted["id"] not in {candidate["id"] for candidate in after_apply["assignments"]}

    revised = import_pdf(api, project, "signal-v2.pdf", make_pdf(["2 Method", "We replace the experiment."]), bibtex)
    assert revised["paper_id"] == source["paper_id"]
    assert api.post(path, json={"assignment_ids": [candidates[1]["id"]]}).status_code == 409
    current = api.get(f"{PROJECTS}/{project}/method-tree").json()
    assert current["nodes"] == applied.json()["nodes"]
    assert set(api.get(path).json()["no_card_paper_ids"]) == {unread["paper_id"], source["paper_id"]}


def test_preview_rechecks_original_pages_when_card_evidence_is_incomplete(workbench) -> None:
    api, settings = workbench
    project = create_project(api, "Evidence-based methods")
    base = f"{PROJECTS}/{project}"
    path = f"{base}/method-tree-suggestions"
    header = "Hallucination Mitigation in Vision Language Models with Contrastive Decoding"
    actual = "We propose KV cache refinement to mitigate object hallucinations."
    source = import_pdf(api, project, "short.pdf", make_pdf(
        [header, "Abstract", "Vision-language models frequently suffer from object hallucinations."],
        [header, "2 Related Work", "Previous work uses contrastive decoding for visual hallucinations."],
        [header, "3 Method", actual],
        [header, "As shown, many existing hallucination mitigation methods rely on contrastive decoding.",
         "Integrated with contrastive decoding, our framework reinforces visual grounding to reduce hallucinations.",
         "We tune the contrastive decoding coefficient. Contrastive decoding is optional.",
         "Transformer <img> attention maps contrastive decoding Fig. 3: Overview of a baseline figure."],
    ))
    assert start_research(api, project, version_ids=[source["id"]]).status_code == 202
    with httpx.Client(transport=httpx.MockTransport(forbid_external_request)) as client:
        worker = Worker(settings, client=client, parallelism=1)
        try:
            assert worker.once()
        finally:
            worker.close()
    with api.app.state.library.db.connect() as connection:
        connection.execute(
            "UPDATE paper_card_revisions SET card_json = json_set(card_json, '$.fields', json('[]')) WHERE version_id = ?",
            (source["id"],),
        )

    preview = api.get(path).json()
    assert preview["card_count"] == preview["classified_count"] == preview["mechanism_count"] == 1
    assert preview["coarse_count"] == 0
    candidate, = preview["assignments"]
    assert candidate["path"][-1] == "KV 缓存修正"
    assert candidate["evidence"] == {
        "field": "pdf", "quote": actual, "page": 3, "pdf_path": f"{base}/versions/{source['id']}/pdf#page=3",
    }
    assert api.patch(f"{base}/papers/{source['paper_id']}", json={"title": header}).status_code == 200
    assert api.get(path).json()["assignments"] == [candidate]

    with api.app.state.library.db.connect() as connection:
        connection.execute("UPDATE paper_versions SET text_revision = text_revision + 1 WHERE id = ?", (source["id"],))
    assert api.post(path, json={"assignment_ids": [candidate["id"]]}).status_code == 409
    assert api.get(f"{base}/method-tree").json()["nodes"] == []
