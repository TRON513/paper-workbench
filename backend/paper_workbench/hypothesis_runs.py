"""Durable research hypothesis jobs on the Workbench queue."""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import StringConstraints, model_validator

from .config_support import ModelConfig
from .contracts import Question, ShortText, StrictModel
from .harness.model import CompatibleChat, ModelFailure
from .hypothesis_evidence import build_paper_packets, lookup_evidence, verify_report_sources
from .hypothesis_public import search_public_papers
from .hypothesis_timeline import summarize_phase
from .hypothesis_workflow import run_hypothesis_workflow
from .library_store import LibraryStore
from .run_store import Conflict, Lease, LeaseLost, RunStore

Mode = Literal["quick", "standard", "deep"]
HypothesisModel = Literal["api_sol", "api_astra"]
PublicTopic = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=180, pattern=r"^[^\r\n\x00]+$",
)]
MODEL_NAMES = {"api_sol": "gpt-6.2-sol", "api_astra": "gpt-6.2-astra"}
MODEL_CAPS = {"quick": 12, "standard": 24, "deep": 32}
LOOKUP_CAPS = {"quick": 16, "standard": 32, "deep": 48}
TERMINAL = {"completed", "failed", "cancelled"}


class PauseRequested(Exception):
    pass


class HypothesisRequest(StrictModel):
    question: Question
    mode: Mode = "standard"
    model_profile: HypothesisModel = "api_sol"
    source_run_id: UUID | None = None
    method_node_id: UUID | None = None
    parent_run_id: UUID | None = None
    parent_card_id: ShortText | None = None
    public_topic: PublicTopic | None = None

    @model_validator(mode="after")
    def one_scope(self):
        if self.source_run_id and self.method_node_id:
            raise ValueError("请选择一份深度研究或一个方法分支。")
        if (self.parent_run_id is None) != (self.parent_card_id is None):
            raise ValueError("续研需要指定上一轮任务与假设卡。")
        if self.parent_run_id and (self.source_run_id or self.method_node_id):
            raise ValueError("续研使用上一轮冻结的文献和卡片。")
        return self


class HypothesisRuns:
    def __init__(self, library: LibraryStore, runs: RunStore):
        self.library = library
        self.runs = runs

    @staticmethod
    def _timeline(connection, run, status: str, phases: list[str]) -> list[dict]:
        timeline = []
        attempts = {}
        completed = set()
        rows = connection.execute(
            """SELECT type, created_at, payload_json FROM run_events
               WHERE run_id = ? AND type IN ('hypothesis.phase_started', 'hypothesis.phase',
                                             'hypothesis.phase_failed') ORDER BY seq""",
            (run["id"],),
        )
        for row in rows:
            payload = json.loads(row["payload_json"])
            phase = payload["phase"]
            key = (phase, payload.get("epoch"))
            if row["type"] == "hypothesis.phase_started":
                active = status in {"running", "pausing"} and (run["lease_until"] or 0) > time.time()
                item = {
                    "phase": phase, "started_at": row["created_at"],
                    "status": "running" if active and key[1] == run["lease_epoch"] else "interrupted",
                }
                attempts[key] = item
                timeline.append(item)
                continue
            item = attempts.get(key)
            if item is None:
                item = {"phase": phase}
                timeline.append(item)
            item["finished_at"] = row["created_at"]
            if row["type"] == "hypothesis.phase_failed":
                item["status"] = "failed"
            else:
                item["status"] = "completed"
                completed.add(phase)
                if "summary" in payload:
                    item.update({key: payload[key] for key in ("summary", "details", "sources") if key in payload})

        legacy = [phase for phase in phases if not any(
            entry["phase"] == phase and "summary" in entry for entry in timeline
        )]
        if legacy:
            for checkpoint in connection.execute(
                """SELECT phase, data_json FROM hypothesis_checkpoints WHERE run_id = ?
                   AND phase IN (SELECT value FROM json_each(?)) ORDER BY rowid""",
                (run["id"], json.dumps(legacy)),
            ):
                phase = checkpoint["phase"]
                projection = summarize_phase(phase, json.loads(checkpoint["data_json"]))
                if phase in completed:
                    next(item for item in timeline if item["phase"] == phase and item["status"] == "completed").update(projection)
                else:
                    timeline.append({"phase": phase, "status": "completed", **projection})
        return timeline

    @staticmethod
    def _job(connection, project_id: str, run_id: str):
        row = connection.execute(
            """SELECT r.*, h.control, h.scope_json, h.result_json, json_array_length(h.scope_json) AS paper_count
               FROM research_runs r
               JOIN hypothesis_jobs h ON h.run_id = r.id WHERE r.project_id = ? AND r.id = ?""",
            (project_id, run_id),
        ).fetchone()
        if row is None:
            raise LookupError("研究假设任务不存在。")
        return row

    @staticmethod
    def _snapshot(connection, project_id: str, request: HypothesisRequest) -> list[dict]:
        base = """SELECT v.id AS version_id, v.sha256, v.page_count, v.text_revision, p.title,
                         c.id AS card_id, c.card_json
                  FROM paper_versions v JOIN papers p ON p.id = v.paper_id"""
        if request.source_run_id:
            source = str(request.source_run_id)
            if connection.execute(
                """SELECT 1 FROM research_runs r JOIN deep_research_jobs d ON d.run_id = r.id
                   WHERE r.project_id = ? AND r.id = ?""", (project_id, source),
            ).fetchone() is None:
                raise LookupError("指定的深度研究任务不存在。")
            rows = connection.execute(base + """
                JOIN deep_research_items i ON i.version_id = v.id AND i.run_id = ?
                LEFT JOIN paper_card_revisions c ON c.id = i.card_id AND c.source_text_revision = v.text_revision
                WHERE v.project_id = ? ORDER BY i.ordinal""", (source, project_id),
            ).fetchall()
        else:
            member_filter = ""
            params = [project_id]
            if request.method_node_id:
                node_id = str(request.method_node_id)
                if connection.execute(
                    "SELECT 1 FROM method_tree_nodes WHERE project_id = ? AND id = ?", (project_id, node_id),
                ).fetchone() is None:
                    raise LookupError("指定的方法分支不存在。")
                member_filter = """
                    AND v.paper_id IN (
                        WITH RECURSIVE branch(id) AS (
                            SELECT id FROM method_tree_nodes WHERE project_id = ? AND id = ?
                            UNION ALL
                            SELECT n.id FROM method_tree_nodes n JOIN branch b ON b.id = n.parent_id
                            WHERE n.project_id = ?
                        )
                        SELECT a.paper_id FROM method_tree_papers a JOIN branch b ON b.id = a.node_id
                        WHERE a.project_id = ? AND a.suppressed = 0
                    )"""
                params.extend((project_id, node_id, project_id, project_id))
            rows = connection.execute(base + """
                LEFT JOIN paper_card_revisions c ON c.rowid = (
                    SELECT r.rowid FROM paper_card_revisions r
                    WHERE r.version_id = v.id AND r.project_id = v.project_id
                      AND r.source_text_revision = v.text_revision
                    ORDER BY r.status = 'generated' DESC, r.rowid DESC LIMIT 1
                )
                WHERE v.project_id = ? AND v.rowid = (
                    SELECT max(v2.rowid) FROM paper_versions v2 WHERE v2.paper_id = v.paper_id
                )
                """ + member_filter + " ORDER BY v.rowid", params,
            ).fetchall()
        snapshot = []
        for row in rows:
            item = dict(row)
            card = item.pop("card_json")
            item["card"] = json.loads(card) if card else None
            snapshot.append(item)
        if not snapshot:
            raise ValueError("选择的范围没有可研读的论文。")
        return snapshot

    def _detail(self, connection, row, *, include_result: bool = True) -> dict:
        request = json.loads(row["request_json"])
        phases = [item[0] for item in connection.execute(
            "SELECT phase FROM hypothesis_checkpoints WHERE run_id = ? ORDER BY rowid", (row["id"],),
        )]
        status = row["status"]
        if row["control"] == "paused" and status in {"queued", "running"}:
            status = "pausing" if status == "running" and row["lease_until"] > time.time() else "paused"
        elif status == "completed" and row["error"]:
            status = "partial"
        return {
            "id": row["id"], "question": request["question"], "mode": request["mode"],
            "source_run_id": request.get("source_run_id"), "method_node_id": request.get("method_node_id"),
            "parent_run_id": request.get("parent_run_id"), "parent_card_id": request.get("parent_card_id"),
            "public_topic": request.get("public_topic"),
            "memory_count": len(json.loads(row["memory_json"])),
            "model_profile": request["model_profile"], "model_label": row["model_label"],
            "status": status, "error": row["error"], "created_at": row["created_at"],
            "updated_at": row["updated_at"], "model_calls": row["model_calls"],
            "usage": {key: row[key] for key in ("tool_calls", "input_tokens", "output_tokens")},
            "progress": {
                "total": row["paper_count"],
                "phases": phases,
                "latest_phase": phases[-1] if phases else None,
                **({"timeline": self._timeline(connection, row, status, phases)} if include_result else {}),
            },
            "result": json.loads(row["result_json"]) if include_result and row["result_json"] else None,
        }

    @staticmethod
    def _check_scope_revision(connection, project_id: str, scope: list[dict]) -> None:
        current = {
            row["id"]: (row["sha256"], row["page_count"], row["text_revision"])
            for row in connection.execute(
                """SELECT id, sha256, page_count, text_revision FROM paper_versions
                   WHERE project_id = ? AND id IN (SELECT value FROM json_each(?))""",
                (project_id, json.dumps([item["version_id"] for item in scope])),
            )
        }
        if any(current.get(item["version_id"]) != (item["sha256"], item["page_count"], item["text_revision"])
               for item in scope):
            raise ValueError("The frozen PDF scope changed. Start a new hypothesis run.")

    def create(
        self, project_id: str, request: HypothesisRequest, key: str | None, model: ModelConfig | None,
    ) -> dict:
        payload = request.model_dump_json()
        run_id = str(uuid4())
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self.library._require_project(connection, project_id)
            if key is not None:
                prior = connection.execute(
                    """SELECT r.id, r.request_json, h.run_id AS hypothesis_id
                       FROM research_runs r LEFT JOIN hypothesis_jobs h ON h.run_id = r.id
                       WHERE r.project_id = ? AND r.idempotency_key = ?""", (project_id, key),
                ).fetchone()
                if prior:
                    if prior["hypothesis_id"] is None or HypothesisRequest.model_validate_json(prior["request_json"]) != request:
                        raise Conflict("此幂等键已用于另一个任务请求。")
                    return self._detail(connection, self._job(connection, project_id, prior["id"]))
            if model is None or model.label != MODEL_NAMES[request.model_profile]:
                raise ModelFailure("model_not_configured")
            memories = [
                {"id": row["id"], "text": row["text"], "kind": "project_convention"}
                for row in connection.execute(
                    """SELECT id, text FROM project_memories WHERE project_id = ? AND state = 'confirmed'
                       ORDER BY updated_at DESC LIMIT 6""", (project_id,),
                )
            ]
            if request.parent_run_id:
                parent = self._job(connection, project_id, str(request.parent_run_id))
                result = json.loads(parent["result_json"] or "{}")
                card = next((item for item in result.get("cards", []) if item["id"] == request.parent_card_id), None)
                if card is None:
                    raise LookupError("上一轮的假设卡不存在。")
                scope = json.loads(parent["scope_json"])
                memories.append({
                    "id": f"{parent['id']}:{card['id']}", "kind": "prior_hypothesis",
                    "text": card["hypothesis"][:600],
                    "title": card["title"][:200],
                    "status": card["status"],
                    "experiment": card["experiment"][:500],
                    "stop_reason": card["stop_reason"][:500],
                    "pending_check": card.get("pending_check", "")[:360],
                    "objections": [item["claim"][:260] for item in card["objections"]
                                   if not item["resolution"]][-3:],
                    "evidence": [{key: source.get(key) for key in ("version_id", "page", "title")}
                                 for source in card["evidence"][:4]],
                })
            else:
                scope = self._snapshot(connection, project_id, request)
            now = time.time()
            # Hypothesis and deep research use the same library-wide queue class.
            # Their own job records distinguish the workflows.
            connection.execute(
                """INSERT INTO research_runs
                   (id, project_id, request_json, idempotency_key, model_label, model_signature,
                    memory_json, status, created_at, updated_at, job_kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, 'deep_research')""",
                (run_id, project_id, payload, key, model.label, model.signature,
                 json.dumps(memories, ensure_ascii=False), now, now),
            )
            connection.execute(
                "INSERT INTO hypothesis_jobs (run_id, scope_json) VALUES (?, ?)",
                (run_id, json.dumps(scope, ensure_ascii=False)),
            )
            self.runs._event(connection, run_id, "hypothesis.planned", {"papers": len(scope), "mode": request.mode})
            return self._detail(connection, self._job(connection, project_id, run_id))

    def detail(self, project_id: str, run_id: str) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN")
            return self._detail(connection, self._job(connection, project_id, run_id))

    def list(self, project_id: str, limit: int) -> list[dict]:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN")
            self.library._require_project(connection, project_id)
            rows = connection.execute(
                """SELECT r.*, h.control, json_array_length(h.scope_json) AS paper_count
                   FROM research_runs r
                   JOIN hypothesis_jobs h ON h.run_id = r.id WHERE r.project_id = ?
                   ORDER BY r.created_at DESC, r.rowid DESC LIMIT ?""", (project_id, limit),
            ).fetchall()
            return [self._detail(connection, row, include_result=False) for row in rows]

    def control(self, project_id: str, run_id: str, action: str) -> dict:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._job(connection, project_id, run_id)
            if row["status"] in TERMINAL or (action == "resume" and row["control"] != "paused"):
                raise Conflict("当前状态不能执行此操作。")
            if action == "cancel":
                self.runs._finish(connection, run_id, "cancelled")
            else:
                connection.execute(
                    "UPDATE hypothesis_jobs SET control = ? WHERE run_id = ?",
                    ("paused" if action == "pause" else "active", run_id),
                )
                connection.execute("UPDATE research_runs SET updated_at = ? WHERE id = ?", (time.time(), run_id))
            self.runs._event(connection, run_id, f"hypothesis.{action}", {})
            return self._detail(connection, self._job(connection, project_id, run_id))

    def delete(self, project_id: str, run_id: str) -> None:
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._job(connection, project_id, run_id)
            if row["status"] not in TERMINAL:
                raise Conflict("请先完成或取消该任务。")
            connection.execute("DELETE FROM run_events WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM research_runs WHERE id = ?", (run_id,))

    def execute(
        self, lease: Lease, job: dict, model: CompatibleChat | None,
        after_checkpoint: Callable[[str], None] | None = None,
        *, public_client: httpx.Client | None = None,
    ) -> None:
        request = HypothesisRequest.model_validate_json(job["request_json"])
        if (model is None or model.config.signature != job["model_signature"]
                or model.config.label != MODEL_NAMES[request.model_profile]):
            raise ModelFailure("model_configuration_changed")
        project_id = job["project_id"]
        with self.library.db.connect() as connection:
            scope = json.loads(self._job(connection, project_id, lease.run_id)["scope_json"])
            self._check_scope_revision(connection, project_id, scope)

        def checkpoint(phase, operation):
            with self.library.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self.runs._active(connection, lease)
                control = connection.execute(
                    "SELECT control FROM hypothesis_jobs WHERE run_id = ?", (lease.run_id,),
                ).fetchone()[0]
                if control == "paused":
                    raise PauseRequested
                existing = connection.execute(
                    "SELECT data_json FROM hypothesis_checkpoints WHERE run_id = ? AND phase = ?",
                    (lease.run_id, phase),
                ).fetchone()
                if existing is not None:
                    return json.loads(existing[0])
                self.runs._event(connection, lease.run_id, "hypothesis.phase_started", {
                    "phase": phase, "epoch": lease.epoch,
                })
            try:
                result = operation()
            except Exception:
                try:
                    self.runs.record(lease, "hypothesis.phase_failed", {"phase": phase, "epoch": lease.epoch})
                except LeaseLost:
                    pass
                raise
            projection = summarize_phase(phase, result)
            with self.library.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self.runs._active(connection, lease)
                connection.execute(
                    "INSERT INTO hypothesis_checkpoints (run_id, phase, data_json) VALUES (?, ?, ?)",
                    (lease.run_id, phase, json.dumps(result, ensure_ascii=False)),
                )
                connection.execute(
                    "UPDATE research_runs SET updated_at = ? WHERE id = ?", (time.time(), lease.run_id),
                )
                self.runs._event(connection, lease.run_id, "hypothesis.phase", {
                    "phase": phase, "epoch": lease.epoch, **projection,
                })
            if after_checkpoint:
                after_checkpoint(phase)
            return result

        def complete(messages, max_tokens):
            self.runs.reserve(lease, "model", MODEL_CAPS[request.mode])
            reply = model.complete_json_reply(messages, max_tokens=max_tokens, timeout=httpx.Timeout(165, connect=8))
            self.runs.add_usage(lease, reply.prompt_tokens, reply.completion_tokens)
            return reply.message["content"]

        def lookup(query):
            self.runs.reserve(lease, "tool", LOOKUP_CAPS[request.mode])
            return lookup_evidence(self.library, project_id, scope, query)

        def public_lookup(query, lane):
            self.runs.reserve(lease, "tool", LOOKUP_CAPS[request.mode])
            if public_client is not None:
                return search_public_papers(public_client, query, recent=lane == "recent")
            with httpx.Client(timeout=httpx.Timeout(15, connect=5), trust_env=False) as client:
                return search_public_papers(client, query, recent=lane == "recent")

        try:
            papers = checkpoint("corpus", lambda: build_paper_packets(self.library, project_id, scope))
            result = run_hypothesis_workflow(
                question=request.question, papers=papers, lookup=lookup, complete=complete,
                checkpoint=checkpoint, mode=request.mode, memory=json.loads(job["memory_json"]),
                public_topic=request.public_topic, public_lookup=public_lookup if request.public_topic else None,
            )
            def verify():
                verify_report_sources(
                    self.library, project_id, scope, result["cards"],
                    public_sources=result.get("public_research", {}).get("papers", []),
                )
                return {"cards": len(result["cards"]), "citations": len({
                    item["id"] for card in result["cards"] for item in card["evidence"]
                })}

            verified_now = False

            def verify_stage():
                nonlocal verified_now
                checked = verify()
                verified_now = True
                return checked

            checkpoint("verify", verify_stage)
            if not verified_now:
                verify()
        except PauseRequested:
            with self.library.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self.runs._active(connection, lease)
                self.runs._finish(connection, lease.run_id, "queued")
                self.runs._event(connection, lease.run_id, "hypothesis.paused", {})
            return
        result["scope"] = {
            "project_id": project_id, "papers": len(scope),
            "pages": sum(item["page_count"] for item in scope),
            "reused_cards": sum(item["card_id"] is not None for item in papers),
            "source_run_id": str(request.source_run_id) if request.source_run_id else None,
            "method_node_id": str(request.method_node_id) if request.method_node_id else None,
        }
        with self.library.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self.runs._active(connection, lease)
            self._check_scope_revision(connection, project_id, scope)
            connection.execute(
                "UPDATE hypothesis_jobs SET result_json = ? WHERE run_id = ?",
                (json.dumps(result, ensure_ascii=False), lease.run_id),
            )
            self.runs._finish(connection, lease.run_id, "completed", "incomplete_review" if result.get("partial") else None)
            self.runs._event(connection, lease.run_id, "hypothesis.finished", {"cards": len(result["cards"])})
