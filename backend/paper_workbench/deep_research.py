"""Durable project-wide paper reading and reusable evidence cards."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from typing import Literal
from uuid import UUID, uuid4

import httpx
from pydantic import Field, field_validator

from .config_support import ModelConfig
from .contracts import ModelProfile, Question, StrictModel
from .deep_method_inventory import build_method_inventory
from .deep_report import DEFAULT_REPORT_CALLS, build_deep_report
from .harness.model import CompatibleChat, ModelFailure
from .library_store import LibraryStore
from .paper_cards import CARD_CONTRACT, MAX_CARD_CALLS, read_paper_card
from .run_store import BudgetExhausted, Conflict, Lease, RunStore


class ReportPaused(Exception):
    pass


class DeepResearchRequest(StrictModel):
    question: Question
    version_ids: list[UUID] | None = Field(default=None, min_length=1)
    model_profile: ModelProfile | Literal["offline"] = "api"
    max_model_calls: int | None = Field(default=None, ge=1, le=5000)
    refresh_cards: bool = False

    @field_validator("version_ids")
    @classmethod
    def distinct_versions(cls, versions: list[UUID] | None) -> list[UUID] | None:
        if versions is not None and len(versions) != len(set(versions)):
            raise ValueError("Select distinct PDF versions.")
        return versions


def _search_terms(value: str) -> list[str]:
    terms = []
    for word in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", value.casefold()):
        if "\u3400" <= word[0] <= "\u9fff" and len(word) > 1:
            terms.extend(word[index:index + 2] for index in range(len(word) - 1))
        else:
            terms.append(word)
    return list(dict.fromkeys(terms))


class DeepResearch:
    def __init__(self, library: LibraryStore, runs: RunStore):
        self.library = library
        self.runs = runs

    def _job(self, connection, project_id: str, run_id: str):
        row = connection.execute(
            """SELECT r.*, d.control, d.result_json, d.title, d.archived_at, d.report_sections_json
               FROM research_runs r JOIN deep_research_jobs d ON d.run_id = r.id
               WHERE r.project_id = ? AND r.id = ?""", (project_id, run_id),
        ).fetchone()
        if row is None:
            raise LookupError("Deep research task not found.")
        return row

    def create(self, project_id: str, request: DeepResearchRequest, key: str | None, model: ModelConfig | None) -> dict:
        payload = request.model_dump_json(exclude=set() if request.refresh_cards else {"refresh_cards"})
        run_id = str(uuid4())
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                raise LookupError("Project not found.")
            if key is not None:
                prior = connection.execute(
                    "SELECT id, job_kind, request_json FROM research_runs WHERE project_id = ? AND idempotency_key = ?",
                    (project_id, key),
                ).fetchone()
                if prior:
                    if prior["job_kind"] != "deep_research" or prior["request_json"] != payload:
                        raise Conflict("This idempotency key belongs to a different request.")
                    return self._detail(connection, self._job(connection, project_id, prior["id"]))
            if request.model_profile != "offline" and model is None:
                raise ModelFailure("model_not_configured")
            if request.version_ids is None:
                versions = connection.execute(
                    """SELECT id, sha256, page_count, paper_id FROM paper_versions
                       WHERE rowid IN (SELECT max(rowid) FROM paper_versions WHERE project_id = ? GROUP BY paper_id)
                       ORDER BY rowid DESC""", (project_id,),
                ).fetchall()
            else:
                ids = [str(item) for item in request.version_ids]
                by_id = {row["id"]: row for row in connection.execute(
                    """SELECT id, sha256, page_count, paper_id FROM paper_versions WHERE project_id = ?
                       AND id IN (SELECT value FROM json_each(?))""", (project_id, json.dumps(ids)),
                )}
                if len(by_id) != len(ids):
                    raise LookupError("Paper version not found.")
                versions = [by_id[item] for item in ids]
            if not versions or len(versions) != len({row["paper_id"] for row in versions}):
                raise ValueError("Select at least one paper and one version per paper.")
            now = time.time()
            connection.execute(
                """INSERT INTO research_runs
                   (id, project_id, request_json, idempotency_key, model_label, model_signature, memory_json,
                    status, created_at, updated_at, job_kind)
                   VALUES (?, ?, ?, ?, ?, ?, '[]', 'queued', ?, ?, 'deep_research')""",
                (run_id, project_id, payload, key, model.label if model else "offline",
                 model.signature if model else "offline", now, now),
            )
            connection.execute("INSERT INTO deep_research_jobs (run_id) VALUES (?)", (run_id,))
            connection.executemany(
                """INSERT INTO deep_research_items (run_id, ordinal, version_id, sha256, page_count)
                   VALUES (?, ?, ?, ?, ?)""",
                ((run_id, index, row["id"], row["sha256"], row["page_count"]) for index, row in enumerate(versions)),
            )
            self.runs._event(connection, run_id, "deep.planned", {"papers": len(versions)})
            return self._detail(connection, self._job(connection, project_id, run_id))

    def detail(self, project_id: str, run_id: str) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN")
            return self._detail(connection, self._job(connection, project_id, run_id))

    def reanalyze(
        self, project_id: str, run_id: str, model_profile: ModelProfile,
        version_id: str | None, key: str | None, model: ModelConfig | None,
    ) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN")
            previous = self._job(connection, project_id, run_id)
            versions = [row[0] for row in connection.execute(
                "SELECT version_id FROM deep_research_items WHERE run_id = ? ORDER BY ordinal", (run_id,),
            )]
        if version_id is not None and version_id not in versions:
            raise LookupError("Paper version is outside this research task.")
        question = DeepResearchRequest.model_validate_json(previous["request_json"]).question
        request = DeepResearchRequest(
            question=question, model_profile=model_profile, refresh_cards=True,
            version_ids=[UUID(item) for item in ([version_id] if version_id else versions)],
        )
        return self.create(project_id, request, key, model)

    def list(self, project_id: str, *, include_archived: bool = False, limit: int = 30, offset: int = 0) -> list[dict]:
        self.library.check_project(project_id)
        with self.library.db.connect() as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                """SELECT r.*, d.control, d.title, d.archived_at
                   FROM research_runs r JOIN deep_research_jobs d ON d.run_id = r.id
                   WHERE r.project_id = ? AND (? OR d.archived_at IS NULL)
                   ORDER BY r.created_at DESC, r.rowid DESC LIMIT ? OFFSET ?""",
                (project_id, include_archived, limit, offset),
            )
            return [self._detail(connection, row, include_result=False) for row in rows]

    def _detail(self, connection, row, *, include_result: bool = True) -> dict:
        scope = connection.execute(
            """SELECT count(*) AS total,
                      count(*) FILTER (WHERE i.status IN ('completed','reused')) AS completed,
                      count(*) FILTER (WHERE i.status = 'reused') AS reused,
                      count(*) FILTER (WHERE i.status = 'failed') AS failed,
                      coalesce(sum(json_extract(c.card_json, '$.scanned_pages')), 0) AS scanned_pages,
                      coalesce(sum(json_array_length(c.card_json, '$.model_pages')), 0) AS model_pages,
                      coalesce(sum(i.page_count), 0) AS total_pages
               FROM deep_research_items i LEFT JOIN paper_card_revisions c ON c.id = i.card_id WHERE i.run_id = ?""",
            (row["id"],),
        ).fetchone()
        request = json.loads(row["request_json"])
        result = json.loads(row["result_json"]) if include_result and row["result_json"] else None
        if result is not None and scope["total"] and "method_inventory" not in result:
            cards, frozen_scope = self._report_inputs(connection, row["id"])
            result["method_inventory"] = build_method_inventory(cards, scope=frozen_scope)
        saved_sections = []
        if include_result and result is None:
            saved_sections = [section["title"] for section in json.loads(row["report_sections_json"]).values()]
        status = row["status"]
        if row["control"] == "paused" and status in {"queued", "running"}:
            status = "pausing" if status == "running" and row["lease_until"] > time.time() else "paused"
        elif status == "completed" and row["error"]:
            status = "partial"
        return {
            "id": row["id"], "question": request["question"], "model_profile": request["model_profile"],
            "model_label": row["model_label"],
            "title": row["title"] or request["question"], "archived_at": row["archived_at"],
            "status": status, "progress": dict(scope), "model_calls": row["model_calls"],
            "updated_at": row["updated_at"], "error": row["error"], "result": result,
            "saved_sections": saved_sections,
        }

    @staticmethod
    def _report_inputs(connection, run_id: str) -> tuple[list[dict], list[dict]]:
        rows = connection.execute(
            """SELECT i.version_id, i.status, i.error, p.title, c.card_json
               FROM deep_research_items i JOIN paper_versions v ON v.id = i.version_id
               JOIN papers p ON p.id = v.paper_id
               LEFT JOIN paper_card_revisions c ON c.id = i.card_id AND i.status IN ('completed','reused')
               WHERE i.run_id = ? ORDER BY i.ordinal""", (run_id,),
        ).fetchall()
        cards = [json.loads(row["card_json"]) for row in rows if row["card_json"] is not None]
        scope = [{key: row[key] for key in ("version_id", "title", "status", "error")} for row in rows]
        return cards, scope

    def control(self, project_id: str, run_id: str, action: str) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._job(connection, project_id, run_id)
            state = row["status"]
            paused = row["control"] == "paused"
            if row["archived_at"] is not None or (action == "resume" and not paused) or state not in {"queued", "running"}:
                raise Conflict("This action is unavailable for the task's current state.")
            if action == "cancel":
                self.runs._finish(connection, run_id, "cancelled")
                control = "active"
            else:
                control = "paused" if action == "pause" else "active"
            connection.execute("UPDATE deep_research_jobs SET control = ? WHERE run_id = ?", (control, run_id))
            self.runs._event(connection, run_id, f"deep.{action}", {})
            return self._detail(connection, self._job(connection, project_id, run_id))

    def rename(self, project_id: str, run_id: str, title: str) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._job(connection, project_id, run_id)
            if title != row["title"]:
                connection.execute("UPDATE deep_research_jobs SET title = ? WHERE run_id = ?", (title, run_id))
                self.runs._event(connection, run_id, "deep.renamed", {})
                row = self._job(connection, project_id, run_id)
            return self._detail(connection, row)

    def set_archived(self, project_id: str, run_id: str, archived: bool) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._job(connection, project_id, run_id)
            if archived and row["status"] not in {"completed", "failed", "cancelled"}:
                raise Conflict("Finish or cancel the task before archiving it.")
            if archived != (row["archived_at"] is not None):
                connection.execute(
                    "UPDATE deep_research_jobs SET archived_at = ? WHERE run_id = ?",
                    (time.time() if archived else None, run_id),
                )
                event = "deep.archived" if archived else "deep.restored"
                self.runs._event(connection, run_id, event, {})
                row = self._job(connection, project_id, run_id)
            return self._detail(connection, row)

    def delete_history(self, project_id: str, run_id: str) -> None:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._job(connection, project_id, run_id)
            if row["status"] not in {"completed", "failed", "cancelled"}:
                raise Conflict("Finish or cancel the task before deleting it.")
            connection.execute("DELETE FROM deep_research_items WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM deep_research_jobs WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM run_events WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM research_reports WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM run_steps WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM research_runs WHERE id = ? AND project_id = ?", (run_id, project_id))

    def items(self, project_id: str, run_id: str, limit: int, offset: int) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN")
            self._job(connection, project_id, run_id)
            rows = connection.execute(
                """SELECT i.version_id, p.title, i.page_count, i.status, i.card_id, i.error
                   FROM deep_research_items i JOIN paper_versions v ON v.id = i.version_id
                   JOIN papers p ON p.id = v.paper_id WHERE i.run_id = ? ORDER BY i.ordinal LIMIT ? OFFSET ?""",
                (run_id, limit, offset),
            )
            return {"items": [dict(row) for row in rows]}

    def cards(self, project_id: str, query: str, limit: int, offset: int) -> dict:
        self.library.check_project(project_id)
        terms = _search_terms(query)[:24]
        filters = """c.project_id = ? AND c.source_text_revision = v.text_revision AND c.rowid IN
                     (SELECT max(rowid) FROM paper_card_revisions WHERE project_id = ?
                      GROUP BY version_id, status, source_text_revision)
                     AND NOT (c.status = 'evidence_only' AND EXISTS (
                         SELECT 1 FROM paper_card_revisions better
                         WHERE better.project_id = c.project_id AND better.version_id = c.version_id
                           AND better.source_text_revision = c.source_text_revision AND better.status = 'generated'
                     ))"""
        params = [project_id, project_id]
        source = "paper_card_revisions c JOIN paper_versions v ON v.id = c.version_id"
        sort = "c.rowid DESC"
        if terms:
            source += " JOIN paper_card_fts ON paper_card_fts.rowid = c.rowid"
            filters += " AND paper_card_fts MATCH ?"
            params.append(" AND ".join(f'"{term}"' for term in terms))
            sort = "bm25(paper_card_fts), c.rowid DESC"
        with self.library.db.connect() as connection:
            connection.execute("BEGIN")
            total = connection.execute(f"SELECT count(*) FROM {source} WHERE {filters}", params).fetchone()[0]
            rows = connection.execute(
                f"SELECT c.card_json FROM {source} WHERE {filters} ORDER BY {sort} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            return {"items": [json.loads(row[0]) for row in rows], "total": total}

    def card(self, project_id: str, card_id: str) -> dict:
        with self.library.db.connect() as connection:
            row = connection.execute(
                """SELECT c.card_json, c.source_text_revision <> v.text_revision AS outdated
                   FROM paper_card_revisions c JOIN paper_versions v ON v.id = c.version_id
                   WHERE c.project_id = ? AND c.id = ?""", (project_id, card_id),
            ).fetchone()
            if row is None:
                raise LookupError("Paper card not found.")
            card = json.loads(row["card_json"])
            if row["outdated"]:
                card["extraction_outdated"] = True
            return card

    def _checkpoint(self, lease: Lease, item, card: dict | None, reused: bool, error: str | None,
                    text_revision: int) -> None:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            run = self.runs._active(connection, lease)
            current = connection.execute("SELECT text_revision FROM paper_versions WHERE id = ?",
                                         (item["version_id"],)).fetchone()
            if current is not None and current[0] != text_revision:
                raise Conflict("PDF extraction changed during paper analysis. Resume the run to reread it.")
            if card and not reused:
                card["id"] = str(uuid4())
                inserted = connection.execute(
                    """INSERT INTO paper_card_revisions
                       (id, project_id, version_id, run_id, contract, model_signature, status, card_json, source_text_revision)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (card["id"], run["project_id"], item["version_id"], lease.run_id, CARD_CONTRACT,
                     run["model_signature"], card["status"], json.dumps(card, ensure_ascii=False), text_revision),
                )
                fields = [field["text"] for field in card["fields"]]
                metadata = [str(card.get(key) or "") for key in ("doi", "arxiv_id", "authors", "venue")]
                searchable = " ".join([card["title"], *card["topics"], *fields, *metadata])
                connection.execute("INSERT INTO paper_card_fts (rowid, search_text) VALUES (?, ?)",
                                   (inserted.lastrowid, searchable + " " + " ".join(_search_terms(searchable))))
            status = "failed" if error else "reused" if reused else "completed"
            updated = connection.execute(
                """UPDATE deep_research_items SET status = ?, card_id = ?, error = ?
                   WHERE run_id = ? AND version_id = ? AND status = 'pending'""",
                (status, card["id"] if card else None, error, lease.run_id, item["version_id"]),
            )
            if updated.rowcount != 1:
                raise Conflict("The paper checkpoint has already changed.")
            self.runs._event(connection, lease.run_id, "deep.paper", {"version_id": item["version_id"], "status": status})

    def _pause_between_units(self, connection, lease: Lease) -> bool:
        self.runs._active(connection, lease)
        control = connection.execute("SELECT control FROM deep_research_jobs WHERE run_id = ?", (lease.run_id,)).fetchone()
        if control["control"] != "paused":
            return False
        self.runs._finish(connection, lease.run_id, "queued")
        self.runs._event(connection, lease.run_id, "deep.paused", {})
        return True

    def execute(
        self, lease: Lease, job: dict, model: CompatibleChat | None, after_checkpoint: Callable[[str], None] | None,
    ) -> None:
        project = job["project_id"]
        request = DeepResearchRequest.model_validate_json(job["request_json"])
        if request.model_profile != "offline" and (model is None or model.config.signature != job["model_signature"]):
            raise ModelFailure("model_configuration_changed")
        with self.library.db.connect() as connection:
            total = connection.execute("SELECT count(*) FROM deep_research_items WHERE run_id = ?", (lease.run_id,)).fetchone()[0]
            batch = connection.execute(
                """SELECT * FROM deep_research_items WHERE run_id = ? AND status = 'pending' ORDER BY ordinal LIMIT 4""",
                (lease.run_id,),
            ).fetchall()
        maximum = request.max_model_calls or min(total * MAX_CARD_CALLS + DEFAULT_REPORT_CALLS, 5000)
        report_reserve = min(
            DEFAULT_REPORT_CALLS, max(1, maximum - total), maximum,
        )

        def complete(messages, max_tokens, *, reserve_for_report=report_reserve):
            assert model is not None
            try:
                self.runs.reserve(lease, "model", maximum - reserve_for_report)
            except BudgetExhausted as error:
                raise ModelFailure("model_budget_exhausted") from error
            reply = model.complete_json_reply(messages, max_tokens=max_tokens, timeout=httpx.Timeout(110, connect=5))
            self.runs.add_usage(lease, reply.prompt_tokens, reply.completion_tokens)
            return reply.message["content"]

        for item in batch:
            with self.library.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                if self._pause_between_units(connection, lease):
                    return
                existing = None if request.refresh_cards else connection.execute(
                    """SELECT c.card_json, c.source_text_revision FROM paper_card_revisions c
                       JOIN paper_versions v ON v.id = c.version_id AND v.text_revision = c.source_text_revision
                       WHERE c.project_id = ? AND c.version_id = ? AND c.contract = ? AND c.model_signature = ?
                         AND (? = 'offline' OR c.status = 'generated')
                       ORDER BY c.rowid DESC LIMIT 1""",
                    (project, item["version_id"], CARD_CONTRACT, job["model_signature"], request.model_profile),
                ).fetchone()
            card = json.loads(existing[0]) if existing else None
            error = None
            text_revision = 0
            try:
                version = self.library.version(project, item["version_id"], include_organization=True)
                text_revision = version["text_revision"]
                if existing and existing["source_text_revision"] != text_revision:
                    existing, card = None, None
                if version["sha256"] != item["sha256"] or version["page_count"] != item["page_count"]:
                    raise ValueError("Frozen PDF identity changed.")
                with self.library.pdf(project, item["version_id"]).open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                        raise ValueError("Frozen PDF bytes changed.")
                if card is None:
                    card = read_paper_card(self.library, project, version, complete if model else None)
                if not card["fields"]:
                    error = "no_usable_evidence"
            except (LookupError, ValueError, OSError):
                card = None
                error = "pdf_unavailable_or_invalid"
            self._checkpoint(lease, item, card, bool(card and existing), error, text_revision)
            if after_checkpoint:
                after_checkpoint(item["version_id"])

        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._pause_between_units(connection, lease):
                return
            remaining = connection.execute(
                "SELECT 1 FROM deep_research_items WHERE run_id = ? AND status = 'pending' LIMIT 1", (lease.run_id,),
            ).fetchone()
            if remaining:
                self.runs._finish(connection, lease.run_id, "queued")
                return
            cards, frozen_scope = self._report_inputs(connection, lease.run_id)
            prior_sections = json.loads(connection.execute(
                "SELECT report_sections_json FROM deep_research_jobs WHERE run_id = ?", (lease.run_id,),
            ).fetchone()[0])

        def write_report(messages, max_tokens):
            with self.library.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                paused = self._pause_between_units(connection, lease)
            if paused:
                raise ReportPaused
            return complete(messages, max_tokens, reserve_for_report=0)

        def save_section(kind, section):
            with self.library.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self.runs._active(connection, lease)
                connection.execute(
                    "UPDATE deep_research_jobs SET report_sections_json = json_set(report_sections_json, ?, json(?)) WHERE run_id = ?",
                    (f"$.{kind}", json.dumps(section, ensure_ascii=False), lease.run_id),
                )
                self.runs._event(connection, lease.run_id, "deep.section", {"kind": kind})

        try:
            result = build_deep_report(
                request.question, cards, write_report if model else None,
                prior_sections=prior_sections, on_section=save_section, scope=frozen_scope,
            )
        except ReportPaused:
            return
        error = "papers_incomplete" if len(cards) < total else None
        if model and result["narrative_status"] != "generated":
            error = error or "narrative_incomplete"
        if model and any(card["status"] != "generated" or card.get("missing_model_fields") for card in cards):
            error = error or "some_cards_analysis_incomplete"
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self.runs._active(connection, lease)
            connection.execute("UPDATE deep_research_jobs SET result_json = ? WHERE run_id = ?",
                               (json.dumps(result, ensure_ascii=False), lease.run_id))
            self.runs._finish(connection, lease.run_id, "completed", error)
            self.runs._event(connection, lease.run_id, "deep.finished", {"partial": error is not None})
