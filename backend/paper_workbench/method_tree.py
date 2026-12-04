"""Project-specific method categories and their paper memberships."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import NotRequired, TypedDict
from uuid import uuid4

from .db import WorkbenchDatabase
from .run_store import Conflict


class MethodSuggestion(TypedDict):
    key: str
    name: str
    parent_key: NotRequired[str | None]
    description: NotRequired[str]
    paper_ids: NotRequired[Sequence[str]]


class MethodTreeStore:
    def __init__(self, db: WorkbenchDatabase):
        self.db = db

    def get(self, project_id: str) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN")
            self._require_project(connection, project_id)
            return self._snapshot(connection, project_id)

    def create(self, project_id: str, name: str, parent_id: str | None = None, description: str = "") -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_project(connection, project_id)
            if parent_id is not None:
                self._node(connection, project_id, parent_id)
            self._insert_node(connection, project_id, parent_id, name, description)
            return self._snapshot(connection, project_id)

    def update(self, project_id: str, node_id: str, **patch) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            node = self._node(connection, project_id, node_id)
            parent_id = patch.get("parent_id", node["parent_id"])
            if parent_id is not None and parent_id != node["parent_id"]:
                self._node(connection, project_id, parent_id)
                if connection.execute(
                    """WITH RECURSIVE ancestors (id, parent_id) AS (
                           SELECT id, parent_id FROM method_tree_nodes WHERE project_id = ? AND id = ?
                           UNION ALL
                           SELECT n.id, n.parent_id
                           FROM method_tree_nodes n JOIN ancestors a ON n.id = a.parent_id
                           WHERE n.project_id = ?
                       )
                       SELECT 1 FROM ancestors WHERE id = ?""", (project_id, parent_id, project_id, node_id),
                ).fetchone():
                    raise Conflict("A method cannot be moved inside its own subtree.")
            name = patch.get("name", node["name"])
            self._ensure_unique(connection, project_id, parent_id, name, node_id)
            connection.execute(
                """UPDATE method_tree_nodes SET parent_id = ?, name = ?, name_key = ?, description = ?
                   WHERE project_id = ? AND id = ?""",
                (parent_id, name, name.casefold(), patch.get("description", node["description"]), project_id, node_id),
            )
            return self._snapshot(connection, project_id)

    def delete(self, project_id: str, node_id: str) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._node(connection, project_id, node_id)
            if connection.execute(
                "SELECT 1 FROM method_tree_nodes WHERE project_id = ? AND parent_id = ? LIMIT 1",
                (project_id, node_id),
            ).fetchone():
                raise Conflict("Move or delete the child methods first.")
            connection.execute(
                "UPDATE method_tree_seed_nodes SET node_id = NULL WHERE project_id = ? AND node_id = ?",
                (project_id, node_id),
            )
            connection.execute("DELETE FROM method_tree_nodes WHERE project_id = ? AND id = ?", (project_id, node_id))
            return self._snapshot(connection, project_id)

    def assign(self, project_id: str, node_id: str, paper_id: str, *, assigned: bool) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._node(connection, project_id, node_id)
            if not connection.execute(
                "SELECT 1 FROM papers WHERE project_id = ? AND id = ?", (project_id, paper_id),
            ).fetchone():
                raise LookupError("Paper not found in this project.")
            # Keep an explicit manual removal so a later seed cannot bring it back.
            connection.execute(
                """INSERT INTO method_tree_papers(project_id, node_id, paper_id, suppressed)
                   VALUES (?, ?, ?, ?) ON CONFLICT(project_id, node_id, paper_id)
                   DO UPDATE SET suppressed = excluded.suppressed""",
                (project_id, node_id, paper_id, not assigned),
            )
            return self._snapshot(connection, project_id)

    def seed(
        self, project_id: str, suggestions: Sequence[MethodSuggestion], *,
        expected_versions: Mapping[str, str] | None = None,
        expected_text_revisions: Mapping[str, int] | None = None,
    ) -> dict:
        """Merge candidate methods and paper memberships, honoring manual edits and removals."""
        ordered = self._order_suggestions(suggestions)
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_project(connection, project_id)
            seeded = {row["seed_key"]: row["node_id"] for row in connection.execute(
                "SELECT seed_key, node_id FROM method_tree_seed_nodes WHERE project_id = ?", (project_id,),
            )}
            papers = self._papers(connection, project_id)
            latest_versions = {paper["id"]: paper["version_id"] for paper in papers}
            if expected_versions and any(latest_versions.get(key) != version for key, version in expected_versions.items()):
                raise Conflict("Paper versions have changed. Refresh the method suggestions.")
            if expected_text_revisions:
                text_revisions = dict(connection.execute(
                    "SELECT id, text_revision FROM paper_versions WHERE project_id = ?", (project_id,),
                ))
                if any(text_revisions.get(version) != revision for version, revision in expected_text_revisions.items()):
                    raise Conflict("PDF 文本已更新，请重新生成分类建议。")
            for item in ordered:
                key, parent_key = item["key"], item.get("parent_key")
                if key not in seeded:
                    parent_id = seeded.get(parent_key)
                    node_id = None
                    if parent_key is None or parent_id is not None:
                        name = item["name"].strip()
                        row = self._sibling(connection, project_id, parent_id, name)
                        node_id = (
                            row["id"] if row else self._insert_node(
                                connection, project_id, parent_id, name, item.get("description", "").strip(),
                            )
                        )
                    seeded[key] = node_id
                    connection.execute(
                        "INSERT INTO method_tree_seed_nodes(project_id, seed_key, node_id) VALUES (?, ?, ?)",
                        (project_id, key, node_id),
                    )
                if seeded[key] is not None:
                    connection.executemany(
                        """INSERT INTO method_tree_papers(project_id, node_id, paper_id) VALUES (?, ?, ?)
                           ON CONFLICT(project_id, node_id, paper_id) DO NOTHING""",
                        [(project_id, seeded[key], paper_id)
                         for paper_id in dict.fromkeys(item.get("paper_ids", ())) if paper_id in latest_versions],
                    )
            return self._snapshot(connection, project_id)

    @staticmethod
    def _order_suggestions(suggestions: Sequence[MethodSuggestion]) -> list[MethodSuggestion]:
        items = {item["key"]: item for item in suggestions}
        if len(items) != len(suggestions) or any(not key for key in items):
            raise ValueError("Method suggestion keys must be unique and nonempty.")
        children: dict[str | None, list[MethodSuggestion]] = defaultdict(list)
        for item in suggestions:
            parent_key = item.get("parent_key")
            if parent_key is not None and parent_key not in items:
                raise ValueError("Method suggestion parent is missing.")
            if not item["name"].strip() or len(item["name"].strip().splitlines()) != 1:
                raise ValueError("Method suggestion names must fit on one line.")
            children[parent_key].append(item)
        ordered = children[None].copy()
        for item in ordered:
            ordered.extend(children[item["key"]])
        if len(ordered) != len(items):
            raise ValueError("Method suggestions contain a cycle.")
        return ordered

    @staticmethod
    def _require_project(connection: sqlite3.Connection, project_id: str) -> None:
        if not connection.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
            raise LookupError("Project not found.")

    @staticmethod
    def _node(connection: sqlite3.Connection, project_id: str, node_id: str) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM method_tree_nodes WHERE project_id = ? AND id = ?", (project_id, node_id),
        ).fetchone()
        if row is None:
            raise LookupError("Method not found in this project.")
        return row

    @staticmethod
    def _sibling(connection: sqlite3.Connection, project_id: str, parent_id: str | None, name: str) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT id FROM method_tree_nodes WHERE project_id = ? AND parent_id IS ? AND name_key = ?",
            (project_id, parent_id, name.casefold()),
        ).fetchone()

    @classmethod
    def _ensure_unique(
        cls, connection: sqlite3.Connection, project_id: str, parent_id: str | None,
        name: str, existing_id: str | None = None,
    ) -> None:
        duplicate = cls._sibling(connection, project_id, parent_id, name)
        if duplicate and duplicate["id"] != existing_id:
            raise Conflict("A method with this name already exists under the same parent.")

    @classmethod
    def _insert_node(
        cls, connection: sqlite3.Connection, project_id: str, parent_id: str | None, name: str, description: str,
    ) -> str:
        cls._ensure_unique(connection, project_id, parent_id, name)
        node_id = str(uuid4())
        connection.execute(
            """INSERT INTO method_tree_nodes(id, project_id, parent_id, name, name_key, description)
               VALUES (?, ?, ?, ?, ?, ?)""", (node_id, project_id, parent_id, name, name.casefold(), description),
        )
        return node_id

    @staticmethod
    def _papers(connection: sqlite3.Connection, project_id: str) -> list[dict]:
        return [dict(row) for row in connection.execute(
            """SELECT p.id, p.title, v.id AS version_id FROM papers p
               LEFT JOIN paper_versions v ON v.rowid = (
                   SELECT max(rowid) FROM paper_versions WHERE project_id = p.project_id AND paper_id = p.id
               )
               WHERE p.project_id = ? ORDER BY p.title COLLATE NOCASE, p.rowid""", (project_id,),
        )]

    @classmethod
    def _snapshot(cls, connection: sqlite3.Connection, project_id: str) -> dict:
        nodes = [dict(row) for row in connection.execute(
            """SELECT id, parent_id, name, description FROM method_tree_nodes
               WHERE project_id = ? ORDER BY rowid""", (project_id,),
        )]
        papers = cls._papers(connection, project_id)
        direct = defaultdict(list)
        assigned = set()
        for row in connection.execute(
            """SELECT m.node_id, m.paper_id FROM method_tree_papers m JOIN papers p ON p.id = m.paper_id
               WHERE m.project_id = ? AND m.suppressed = 0 ORDER BY p.title COLLATE NOCASE, p.rowid""", (project_id,),
        ):
            direct[row["node_id"]].append(row["paper_id"])
            assigned.add(row["paper_id"])
        counts = dict(connection.execute(
            """WITH RECURSIVE lineage (ancestor_id, descendant_id) AS (
                   SELECT id, id FROM method_tree_nodes WHERE project_id = ?
                   UNION ALL
                   SELECT l.ancestor_id, n.id
                   FROM lineage l JOIN method_tree_nodes n ON n.parent_id = l.descendant_id
                   WHERE n.project_id = ?
               )
               SELECT l.ancestor_id, count(DISTINCT m.paper_id)
               FROM lineage l LEFT JOIN method_tree_papers m
               ON m.project_id = ? AND m.node_id = l.descendant_id AND m.suppressed = 0
               GROUP BY l.ancestor_id""", (project_id, project_id, project_id),
        ))
        for node in nodes:
            paper_ids = direct[node["id"]]
            node.update(paper_ids=paper_ids, direct_count=len(paper_ids), subtree_count=counts[node["id"]])
        return {
            "nodes": nodes,
            "papers": papers,
            "unassigned_paper_ids": [paper["id"] for paper in papers if paper["id"] not in assigned],
        }
