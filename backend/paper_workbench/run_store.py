from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from .contracts import FollowUpScope, RunRequest
from .db import WorkbenchDatabase


class Conflict(Exception):
    pass


class LeaseLost(Exception):
    pass


class BudgetExhausted(Exception):
    pass


@dataclass(frozen=True)
class Lease:
    run_id: str
    owner: str
    epoch: int


class RunStore:
    def __init__(self, db: WorkbenchDatabase):
        self.db = db

    @staticmethod
    def _run(connection: sqlite3.Connection, project_id: str, run_id: str) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM research_runs WHERE project_id = ? AND id = ?", (project_id, run_id)
        ).fetchone()
        if row is None:
            raise LookupError("Run not found.")
        return row

    @staticmethod
    def _event(connection: sqlite3.Connection, run_id: str, event: str, payload: dict) -> None:
        connection.execute(
            """
            INSERT INTO run_events (run_id, seq, type, created_at, payload_json)
            SELECT ?, coalesce(max(seq), 0) + 1, ?, ?, ? FROM run_events WHERE run_id = ?
            """,
            (run_id, event, time.time(), json.dumps(payload, ensure_ascii=False), run_id),
        )

    @staticmethod
    def _steps(connection: sqlite3.Connection, run_id: str) -> list[dict]:
        steps = []
        for row in connection.execute("SELECT * FROM run_steps WHERE run_id = ? ORDER BY rowid", (run_id,)):
            step = dict(row)
            step["dependencies"] = json.loads(step.pop("deps_json"))
            steps.append(step)
        return steps

    @staticmethod
    def _ensure_verify_step(connection: sqlite3.Connection, run_id: str) -> bool:
        inserted = connection.execute(
            """
            INSERT INTO run_steps (run_id, step_id, kind, deps_json) VALUES (?, 'verify', 'verify', '["compare"]')
            ON CONFLICT (run_id, step_id) DO NOTHING
            """,
            (run_id,),
        )
        return inserted.rowcount == 1

    @classmethod
    def _detail(cls, connection: sqlite3.Connection, row: sqlite3.Row) -> dict:
        report_revision = connection.execute(
            "SELECT max(revision) FROM research_reports WHERE run_id = ?", (row["id"],),
        ).fetchone()[0]
        return {
            "id": row["id"], "project_id": row["project_id"], "status": row["status"],
            "request": json.loads(row["request_json"]), "model_label": row["model_label"],
            "created_at": row["created_at"], "generation": row["generation"], "error": row["error"],
            "report_revision": report_revision,
            "usage": {key: row[key] for key in ("tool_calls", "model_calls", "input_tokens", "output_tokens")},
            "steps": [
                {key: value for key, value in step.items() if key not in {"run_id", "checkpoint_json"}}
                for step in cls._steps(connection, row["id"])
            ],
        }

    def list(self, project_id: str) -> list[dict]:
        with self.db.connect() as connection:
            return [dict(row) for row in connection.execute(
                """
                SELECT id, status, created_at, json_extract(request_json, '$.question') AS question,
                    json_extract(request_json, '$.skill') AS skill
                FROM research_runs WHERE project_id = ? AND job_kind = 'standard' ORDER BY created_at DESC LIMIT 50
                """, (project_id,),
            )]

    def create(self, project_id: str, request: RunRequest, key: str | None, model_label: str,
               model_signature: str | None = None) -> dict:
        request_json = request.model_dump_json()
        run_id = str(uuid4())
        now = time.time()
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
                raise LookupError("Project not found.")
            if key is not None:
                prior = connection.execute(
                    "SELECT * FROM research_runs WHERE project_id = ? AND idempotency_key = ?", (project_id, key),
                ).fetchone()
                if prior is not None:
                    if prior["job_kind"] != "standard":
                        raise Conflict("This idempotency key belongs to a different request.")
                    previous_request = RunRequest.model_validate_json(prior["request_json"])
                    if previous_request.mode == "model" and previous_request.model_profile is None:
                        previous_request = previous_request.model_copy(update={"model_profile": "local"})
                    if previous_request != request:
                        raise Conflict("This idempotency key belongs to a different request.")
                    return self._detail(connection, prior)
            memories = connection.execute(
                """
                SELECT id, text FROM project_memories WHERE project_id = ? AND state = 'confirmed'
                ORDER BY updated_at DESC LIMIT 6
                """, (project_id,),
            ).fetchall()
            connection.execute(
                """
                INSERT INTO research_runs
                    (id, project_id, request_json, idempotency_key, model_label, model_signature, memory_json,
                     status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (run_id, project_id, request_json, key, model_label, model_signature,
                 json.dumps([dict(row) for row in memories]), now, now),
            )
            dependencies = []
            for version in request.version_ids:
                step_id = f"collect:{version}"
                dependencies.append(step_id)
                connection.execute(
                    "INSERT INTO run_steps (run_id, step_id, kind, version_id, deps_json) VALUES (?, ?, 'collect', ?, '[]')",
                    (run_id, step_id, str(version)),
                )
            connection.execute(
                "INSERT INTO run_steps (run_id, step_id, kind, deps_json) VALUES (?, 'compare', 'compare', ?)",
                (run_id, json.dumps(dependencies)),
            )
            self._ensure_verify_step(connection, run_id)
            self._event(connection, run_id, "run.queued", {"version_ids": [str(item) for item in request.version_ids]})
            self._event(connection, run_id, "plan.created", {"steps": dependencies + ["compare", "verify"]})
            return self._detail(connection, self._run(connection, project_id, run_id))

    def detail(self, project_id: str, run_id: str) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN")
            return self._detail(connection, self._standard(connection, project_id, run_id))

    def _standard(self, connection: sqlite3.Connection, project_id: str, run_id: str) -> sqlite3.Row:
        row = self._run(connection, project_id, run_id)
        if row["job_kind"] != "standard":
            raise LookupError("Run not found.")
        return row

    def events(self, project_id: str, run_id: str, after: int) -> tuple[str, list[dict]]:
        with self.db.connect() as connection:
            connection.execute("BEGIN")
            row = self._standard(connection, project_id, run_id)
            events = connection.execute(
                "SELECT seq, type, created_at, payload_json FROM run_events WHERE run_id = ? AND seq > ? ORDER BY seq LIMIT 100",
                (run_id, after),
            )
            return row["status"], [
                {"seq": event["seq"], "type": event["type"], "created_at": event["created_at"],
                 "payload": json.loads(event["payload_json"])}
                for event in events
            ]

    def claim(self, owner: str, seconds: float) -> tuple[Lease, dict] | None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = connection.execute(
                """
                SELECT r.*, h.run_id IS NOT NULL AS is_hypothesis
                FROM research_runs r LEFT JOIN deep_research_jobs d ON d.run_id = r.id
                LEFT JOIN hypothesis_jobs h ON h.run_id = r.id
                WHERE (r.status = 'queued' OR (r.status = 'running' AND r.lease_until <= ?))
                  AND coalesce(d.control, h.control, 'active') = 'active'
                ORDER BY CASE r.job_kind WHEN 'standard' THEN r.created_at ELSE r.updated_at END LIMIT 1
                """, (now,),
            ).fetchone()
            if row is None:
                return None
            lease = Lease(row["id"], owner, row["lease_epoch"] + 1)
            connection.execute(
                """
                UPDATE research_runs SET status = 'running', lease_owner = ?, lease_epoch = ?, lease_until = ?, updated_at = ?
                WHERE id = ?
                """, (owner, lease.epoch, now + seconds, now, lease.run_id),
            )
            if row["status"] == "running":
                connection.execute(
                    "UPDATE run_steps SET status = 'pending' WHERE run_id = ? AND status = 'running'", (lease.run_id,),
                )
            if row["job_kind"] == "standard" and self._ensure_verify_step(connection, lease.run_id):
                self._event(connection, lease.run_id, "plan.extended", {"steps": ["verify"]})
            self._event(connection, lease.run_id, "run.resumed" if row["status"] == "running" else "run.started", {
                "epoch": lease.epoch, "generation": row["generation"],
                "memory_ids": [item["id"] for item in json.loads(row["memory_json"])],
            })
            job = dict(row)
            job["steps"] = self._steps(connection, lease.run_id)
            return lease, job

    @staticmethod
    def _active(connection: sqlite3.Connection, lease: Lease) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT * FROM research_runs WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_epoch = ?
            AND lease_until > ?
            """, (lease.run_id, lease.owner, lease.epoch, time.time()),
        ).fetchone()
        if row is None:
            raise LeaseLost("The run lease expired, changed, or was cancelled.")
        return row

    def heartbeat(self, lease: Lease, seconds: float) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._active(connection, lease)
            connection.execute(
                "UPDATE research_runs SET lease_until = ? WHERE id = ?", (time.time() + seconds, lease.run_id),
            )

    def record(self, lease: Lease, event: str, payload: dict) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._active(connection, lease)
            self._event(connection, lease.run_id, event, payload)

    def reserve(self, lease: Lease, kind: Literal["tool", "model"], maximum: int) -> None:
        counter = "tool_calls" if kind == "tool" else "model_calls"
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._active(connection, lease)
            if row[counter] >= maximum:
                raise BudgetExhausted(f"{kind}_budget_exhausted")
            connection.execute(f"UPDATE research_runs SET {counter} = {counter} + 1 WHERE id = ?", (lease.run_id,))

    def add_usage(self, lease: Lease, prompt: int, completion: int) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._active(connection, lease)
            connection.execute(
                "UPDATE research_runs SET input_tokens = input_tokens + ?, output_tokens = output_tokens + ? WHERE id = ?",
                (prompt, completion, lease.run_id),
            )

    def start_step(self, lease: Lease, step_id: str) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._active(connection, lease)
            if step_id == "verify":
                compare = connection.execute(
                    "SELECT status FROM run_steps WHERE run_id = ? AND step_id = 'compare'", (lease.run_id,),
                ).fetchone()
                if compare is None or compare["status"] != "completed":
                    raise Conflict("Build the report before verifying it.")
            started = connection.execute(
                """
                UPDATE run_steps SET status = 'running', attempts = attempts + 1
                WHERE run_id = ? AND step_id = ? AND status = 'pending'
                RETURNING attempts
                """, (lease.run_id, step_id),
            ).fetchone()
            if started is None:
                raise Conflict("Step is not pending.")
            self._event(connection, lease.run_id, "step.started", {"step_id": step_id, "attempt": started["attempts"]})

    def checkpoint(self, lease: Lease, step_id: str, result: dict) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._active(connection, lease)
            self._checkpoint(connection, lease.run_id, step_id, result)

    def save_compare_progress(self, lease: Lease, state: dict) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._active(connection, lease)
            updated = connection.execute(
                "UPDATE run_steps SET checkpoint_json = ? WHERE run_id = ? AND step_id = 'compare' AND status = 'running'",
                (json.dumps(state, ensure_ascii=False), lease.run_id),
            )
            if updated.rowcount != 1:
                raise Conflict("Compare step is not running.")
            progress = state.get("active") if "survey_version" in state else state
            if progress:
                self._event(connection, lease.run_id, "research.stage", progress["state"]["stages"][-1])

    @classmethod
    def _checkpoint(cls, connection: sqlite3.Connection, run_id: str, step_id: str, result: dict) -> None:
        updated = connection.execute(
            "UPDATE run_steps SET status = 'completed', checkpoint_json = ? WHERE run_id = ? AND step_id = ? AND status = 'running'",
            (json.dumps(result, ensure_ascii=False), run_id, step_id),
        )
        if updated.rowcount != 1:
            raise Conflict("Step is not running.")
        cls._event(connection, run_id, "step.completed", {"step_id": step_id})

    def publish(self, lease: Lease, result: dict) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._active(connection, lease)
            verification = connection.execute(
                "SELECT 1 FROM run_steps WHERE run_id = ? AND step_id = 'verify'", (lease.run_id,),
            ).fetchone()
            if verification:
                verdict = result.get("verification")
                if not isinstance(verdict, dict) or not verdict:
                    raise Conflict("Save a verification result before publishing the report.")
                self._checkpoint(connection, lease.run_id, "verify", verdict)
            else:
                self._checkpoint(connection, lease.run_id, "compare", {"paper_count": len(result["papers"])})
            if row["generation"] > 1:
                result = {**result, "parent_revision": self._report(connection, row["id"])["revision"]}
            revision = self._append_report(connection, row, result, "draft")
            self._finish(connection, row["id"], "awaiting_review")
            self._event(connection, row["id"], "report.ready", {"revision": revision})

    def fail(self, lease: Lease, message: str) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._active(connection, lease)
            self._finish(connection, lease.run_id, "failed", message)
            self._event(connection, lease.run_id, "run.failed", {"message": message})

    def cancel(self, project_id: str, run_id: str) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._standard(connection, project_id, run_id)
            if row["status"] == "cancelled":
                return self._detail(connection, row)
            if row["status"] not in {"queued", "running"}:
                raise Conflict("Only a queued or running task can be cancelled.")
            self._finish(connection, run_id, "cancelled")
            self._event(connection, run_id, "run.cancelled", {})
            return self._detail(connection, self._run(connection, project_id, run_id))

    @staticmethod
    def _finish(connection: sqlite3.Connection, run_id: str, status: str, error: str | None = None) -> None:
        connection.execute(
            """
            UPDATE research_runs SET status = ?, error = ?, updated_at = ?, lease_owner = NULL, lease_until = NULL
            WHERE id = ?
            """, (status, error, time.time(), run_id),
        )

    def report(self, project_id: str, run_id: str, revision: int | None = None) -> dict:
        with self.db.connect() as connection:
            self._standard(connection, project_id, run_id)
            return self._report(connection, run_id, revision)

    def revisions(self, project_id: str, run_id: str) -> list[dict]:
        with self.db.connect() as connection:
            self._standard(connection, project_id, run_id)
            return [dict(row) for row in connection.execute(
                """
                SELECT revision, state AS review_state, json_extract(report_json, '$.generation') AS generation,
                    json_extract(report_json, '$.parent_revision') AS parent_revision
                FROM research_reports WHERE run_id = ? ORDER BY revision DESC
                """, (run_id,),
            )]

    @staticmethod
    def _report(connection: sqlite3.Connection, run_id: str, revision: int | None = None) -> dict:
        row = connection.execute(
            """
            SELECT report_json FROM research_reports WHERE run_id = ? AND (? IS NULL OR revision = ?)
            ORDER BY revision DESC LIMIT 1
            """, (run_id, revision, revision),
        ).fetchone()
        if row is None:
            raise LookupError("Report revision not found.")
        return json.loads(row["report_json"])

    @staticmethod
    def _append_report(connection: sqlite3.Connection, row: sqlite3.Row, report: dict, state: str) -> int:
        revision = connection.execute(
            "SELECT coalesce(max(revision), 0) + 1 FROM research_reports WHERE run_id = ?", (row["id"],),
        ).fetchone()[0]
        report = {**report, "revision": revision, "review_state": state, "run_id": row["id"], "project_id": row["project_id"]}
        connection.execute(
            "INSERT INTO research_reports (run_id, revision, state, report_json) VALUES (?, ?, ?, ?)",
            (row["id"], revision, state, json.dumps(report, ensure_ascii=False)),
        )
        return revision

    def save_review(
        self, project_id: str, run_id: str, expected: int, report: dict | None, note: str, *, scope: FollowUpScope | None = None,
    ) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._run(connection, project_id, run_id)
            current = self._report(connection, run_id)
            if row["status"] != "awaiting_review" or current["revision"] != expected:
                raise Conflict("The report changed. Reload the latest revision.")
            if report is not None:
                revision = self._append_report(connection, row, report, "confirmed")
                self._finish(connection, run_id, "completed")
                self._event(connection, run_id, "review.confirmed", {"revision": revision, "parent_revision": expected})
                return {"status": "completed", "revision": revision}
            connection.execute(
                """
                UPDATE research_runs SET status = 'queued', generation = generation + 1, followup_note = ?, followup_scope_json = ?,
                    updated_at = ?, tool_calls = 0, model_calls = 0, input_tokens = 0, output_tokens = 0
                WHERE id = ?
                """, (note, scope.model_dump_json() if scope is not None else None, time.time(), run_id),
            )
            versions = [str(version) for version in scope.version_ids] if scope else []
            # Keep completed collectors outside the scope. Rebuild and verify the new report.
            self._ensure_verify_step(connection, run_id)
            connection.execute(
                """
                UPDATE run_steps SET status = 'pending', checkpoint_json = NULL
                WHERE run_id = ? AND (kind IN ('compare', 'verify') OR ? = '[]'
                    OR version_id IN (SELECT value FROM json_each(?)))
                """, (run_id, json.dumps(versions), json.dumps(versions)),
            )
            self._event(connection, run_id, "review.follow_up", {
                "parent_revision": expected, "note": note, **({"scope": scope.model_dump(mode="json")} if scope else {}),
            })
            return {"status": "queued", "revision": expected}

    def memories(self, project_id: str) -> list[dict]:
        with self.db.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT id, text, state, updated_at FROM project_memories WHERE project_id = ? ORDER BY updated_at DESC",
                (project_id,),
            )]

    def propose_memory(self, project_id: str, text: str) -> dict:
        memory = {"id": str(uuid4()), "text": text, "state": "candidate", "updated_at": time.time()}
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
                raise LookupError("Project not found.")
            connection.execute(
                "INSERT INTO project_memories (id, project_id, text, state, updated_at) VALUES (:id, :project, :text, :state, :updated_at)",
                {**memory, "project": project_id},
            )
        return memory

    def update_memory(self, project_id: str, memory_id: str, state: Literal["confirmed", "revoked"]) -> dict:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            memory = connection.execute(
                "SELECT id, text, state, updated_at FROM project_memories WHERE project_id = ? AND id = ?", (project_id, memory_id),
            ).fetchone()
            if memory is None:
                raise LookupError("Memory not found.")
            if memory["state"] == state:
                return dict(memory)
            if state == "confirmed" and memory["state"] == "revoked":
                raise Conflict("A revoked memory needs a new review candidate.")
            now = time.time()
            connection.execute("UPDATE project_memories SET state = ?, updated_at = ? WHERE id = ?", (state, now, memory_id))
            return {**dict(memory), "state": state, "updated_at": now}
