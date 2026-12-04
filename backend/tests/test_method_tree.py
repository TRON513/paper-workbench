import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import paper_workbench.db as database
from paper_workbench.api import create_app
from paper_workbench.config import Settings
from paper_workbench.method_tree import MethodTreeStore
from paper_workbench.run_store import Conflict
from test_workbench import PROJECTS, create_project, import_pdf, make_pdf, workbench


def create_node(api, path, name, parent_id=None):
    response = api.post(path, json={"name": name, "parent_id": parent_id})
    assert response.status_code == 201, response.text
    return next(node["id"] for node in response.json()["nodes"]
                if node["name"] == name and node["parent_id"] == parent_id)


def node_rows(snapshot):
    return {node["id"]: node for node in snapshot["nodes"]}


def test_method_tree_tallies_distinct_subtree_papers_after_moves(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Pruning methods")
    path = f"{PROJECTS}/{project}/method-tree"
    one = import_pdf(api, project, "one.pdf", make_pdf(["We use attention scores to prune tokens."]))
    two = import_pdf(api, project, "two.pdf", make_pdf(["We use cluster similarity for pruning."]))
    paper_ids = [one["paper_id"], two["paper_id"]]
    initial = api.get(path).json()
    assert initial["nodes"] == []
    assert set(initial["unassigned_paper_ids"]) == set(paper_ids)
    assert {row["id"]: row["version_id"] for row in initial["papers"]} == dict(zip(paper_ids, [one["id"], two["id"]]))

    root = create_node(api, path, "Token pruning")
    left = create_node(api, path, "Attention", root)
    right = create_node(api, path, "Similarity", root)
    nested = create_node(api, path, "Early layers", left)
    for node_id, paper_id in [(left, paper_ids[0]), (right, paper_ids[0]), (nested, paper_ids[1])]:
        assert api.put(f"{path}/{node_id}/papers/{paper_id}").status_code == 200
    duplicate = api.put(f"{path}/{left}/papers/{paper_ids[0]}").json()
    rows = node_rows(duplicate)
    assert rows[root]["direct_count"] == 0
    assert rows[root]["subtree_count"] == 2
    assert rows[left]["direct_count"] == 1
    assert rows[left]["subtree_count"] == 2
    assert rows[left]["paper_ids"] == [paper_ids[0]]
    assert duplicate["unassigned_paper_ids"] == []

    assert api.patch(f"{path}/{root}", json={"parent_id": nested}).status_code == 409
    assert api.patch(f"{path}/{left}", json={"parent_id": left}).status_code == 409
    assert api.delete(f"{path}/{left}").status_code == 409
    assert api.post(path, json={"name": "  TOKEN PRUNING  "}).status_code == 409
    assert api.patch(f"{path}/{right}", json={"name": "ATTENTION"}).status_code == 409
    assert api.patch(f"{path}/{right}", json={"name": None}).status_code == 422
    assert api.patch(f"{path}/{right}", json={"description": None}).status_code == 422
    assert api.patch(f"{path}/{right}", json={}).status_code == 422
    assert api.patch(f"{path}/{right}", json={"name": "A\nB"}).status_code == 422

    moved = api.patch(f"{path}/{nested}", json={"parent_id": None, "name": "  Stages  ", "description": "By layer"})
    assert moved.status_code == 200, moved.text
    rows = node_rows(moved.json())
    assert rows[root]["subtree_count"] == 1
    assert rows[nested]["description"] == "By layer" and rows[nested]["parent_id"] is None
    removed = api.delete(f"{path}/{left}/papers/{paper_ids[0]}").json()
    assert node_rows(removed)[left]["paper_ids"] == []
    assert removed["unassigned_paper_ids"] == []
    assert api.delete(f"{path}/{left}/papers/{paper_ids[0]}").json() == removed
    deleted = api.delete(f"{path}/{right}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["unassigned_paper_ids"] == [paper_ids[0]]
    assert set(row["id"] for row in deleted.json()["papers"]) == set(paper_ids)
    assert api.get(f"{PROJECTS}/{project}/versions/{one['id']}/pdf").status_code == 200


def test_method_tree_cannot_reference_other_projects(workbench) -> None:
    api, _ = workbench
    first = create_project(api, "First project")
    second = create_project(api, "Other project")
    first_path = f"{PROJECTS}/{first}/method-tree"
    second_path = f"{PROJECTS}/{second}/method-tree"
    first_root = create_node(api, first_path, "Same name")
    second_root = create_node(api, second_path, "Same name")
    foreign_paper = import_pdf(api, second, "other.pdf", make_pdf(["We detail a pipeline."]))["paper_id"]
    assert api.get(f"{PROJECTS}/{uuid4()}/method-tree").status_code == 404
    assert api.post(first_path, json={"name": "Child", "parent_id": second_root}).status_code == 404
    assert api.patch(f"{first_path}/{first_root}", json={"parent_id": second_root}).status_code == 404
    assert api.delete(f"{first_path}/{second_root}").status_code == 404
    assert api.put(f"{first_path}/{first_root}/papers/{foreign_paper}").status_code == 404
    assert api.delete(f"{first_path}/{first_root}/papers/{foreign_paper}").status_code == 404
    assert api.get(first_path).json()["papers"] == []
    # Check the SQLite constraints independently from the application checks.
    connection = api.app.state.library.db
    with connection.connect() as db, pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO method_tree_papers (project_id, node_id, paper_id) VALUES (?, ?, ?)",
            (first, first_root, foreign_paper),
        )


def test_seeding_preserves_manual_assignments_renames_deletions_and_new_papers(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Curated taxonomy")
    other_project = create_project(api, "Out of scope")
    path = f"{PROJECTS}/{project}/method-tree"
    first = import_pdf(api, project, "first.pdf", make_pdf(["We introduce an attention ranking mechanism."]))["paper_id"]
    second = import_pdf(api, project, "second.pdf", make_pdf(["Our selection is based on text relevance."]))["paper_id"]
    foreign = import_pdf(api, other_project, "foreign.pdf", make_pdf(["Our dataset is out of scope."]))["paper_id"]
    parent = create_node(api, path, "Selection")
    assert api.patch(f"{path}/{parent}", json={"description": "Manually curated"}).status_code == 200
    store = MethodTreeStore(api.app.state.library.db)
    suggestions = [
        {"key": "attention", "parent_key": "selection", "name": "Attention", "paper_ids": [first, foreign]},
        {"key": "selection", "name": "Selection", "description": "Automatic draft"},
    ]
    seeded = store.seed(project, suggestions)
    rows = node_rows(seeded)
    child = next(key for key in rows if key != parent)
    assert rows[parent]["description"] == "Manually curated"
    assert rows[child]["parent_id"] == parent and rows[child]["paper_ids"] == [first]
    assert store.seed(project, suggestions) == seeded

    assert api.patch(f"{path}/{child}", json={"name": "Manually renamed"}).status_code == 200
    assert api.delete(f"{path}/{child}/papers/{first}").status_code == 200
    suggestions[0]["paper_ids"].append(second)
    rerun = node_rows(store.seed(project, suggestions))
    assert rerun[child]["name"] == "Manually renamed" and rerun[child]["paper_ids"] == [second]
    assert api.put(f"{path}/{child}/papers/{first}").status_code == 200
    assert node_rows(store.seed(project, suggestions))[child]["direct_count"] == 2
    assert api.delete(f"{path}/{child}").status_code == 200
    assert node_rows(store.seed(project, suggestions)).keys() == {parent}

    cycle = [{"key": "a", "parent_key": "b", "name": "A"}, {"key": "b", "parent_key": "a", "name": "B"}]
    with pytest.raises(ValueError, match="cycle"):
        store.seed(project, cycle)
    assert node_rows(api.get(path).json()).keys() == {parent}


def test_migration_adds_tree_for_an_existing_project(tmp_path, monkeypatch) -> None:
    migrations = database.MIGRATIONS
    from paper_workbench import library_store

    settings = Settings(_env_file=None, WORKBENCH_DATA_DIR=tmp_path)
    with monkeypatch.context() as legacy:
        legacy.setattr(database, "MIGRATIONS", migrations[:11])
        legacy.setattr(library_store, "_VERSION_COLUMNS", library_store._VERSION_COLUMNS.replace("v.text_revision,", ""))
        with TestClient(create_app(settings)) as api:
            project = create_project(api, "Existing library")
            paper = import_pdf(api, project, "existing.pdf", make_pdf(["An existing archived paper."]))
    with TestClient(create_app(settings)) as api:
        path = f"{PROJECTS}/{project}/method-tree"
        snapshot = api.get(path).json()
        assert snapshot["unassigned_paper_ids"] == [paper["paper_id"]]
        assert snapshot["papers"][0]["version_id"] == paper["id"]
        create_node(api, path, "New method")
        with api.app.state.library.db.connect() as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == len(migrations)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_seed_rejects_outdated_pdf_version_before_writing_tree(workbench) -> None:
    api, _ = workbench
    project = create_project(api, "Evolving corpus")
    citation = "@article{selector, title={Adaptive selector}, doi={10.1234/adaptive}}"
    first = import_pdf(api, project, "first.pdf", make_pdf(["We introduce a method."]), citation)
    latest = import_pdf(api, project, "current.pdf", make_pdf(["We changed our method."]), citation)
    assert first["paper_id"] == latest["paper_id"]
    store = MethodTreeStore(api.app.state.library.db)
    suggestions = [{"key": "selection", "name": "Selection", "paper_ids": [first["paper_id"]]}]
    with pytest.raises(Conflict, match="changed"):
        store.seed(project, suggestions, expected_versions={first["paper_id"]: first["id"]})
    assert store.get(project)["nodes"] == []
    current = store.seed(project, suggestions, expected_versions={first["paper_id"]: latest["id"]})
    assert current["nodes"][0]["direct_count"] == 1
