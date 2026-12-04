from contextlib import contextmanager
import sqlite3

import httpx
import pytest

import paper_workbench.worker_runtime as runtime
from paper_workbench.worker import Worker
from test_workbench import PROJECTS, create_project, enqueue, import_pdf, make_pdf, trace, workbench


def test_readiness_tracks_worker_liveness_and_queue(workbench, monkeypatch) -> None:
    api, _ = workbench
    project = create_project(api, "Runtime readiness")
    paper = import_pdf(api, project, "method.pdf", make_pdf(["We propose a graph search method."]))
    enqueue(api, project, [paper["id"]], skill="paper_review")
    library = api.app.state.library
    runs = api.app.state.workbench_runs
    now = 1000.0
    monkeypatch.setattr(runtime, "time", lambda: now)

    liveness = api.get("/health")
    assert liveness.status_code == 200 and liveness.json() == {"status": "ok"}
    unavailable = api.get("/ready")
    assert unavailable.status_code == 503 and unavailable.headers["Cache-Control"] == "no-store"
    assert unavailable.json() == {
        "status": "unavailable", "worker": "unavailable", "reason": "worker_unavailable", "queued": 1, "running": 0,
    }

    with runtime.worker_heartbeat(library.db, "fixture-worker"):
        ready = api.get("/ready")
        assert ready.status_code == 200
        assert ready.json() == {"status": "ok", "worker": "ready", "queued": 1, "running": 0}
        assert runs.claim("fixture-worker", seconds=30) is not None
        assert api.get("/ready").json() == {"status": "ok", "worker": "ready", "queued": 0, "running": 1}
        now += runtime.HEARTBEAT_TTL + 1
        stale = api.get("/ready")
        assert stale.status_code == 503 and stale.json()["running"] == 1

    with library.db.connect() as connection:
        assert connection.execute("SELECT count(*) FROM workbench_worker_heartbeats").fetchone()[0] == 0


def test_worker_retries_transient_sqlite_lock_during_claim(workbench, monkeypatch) -> None:
    api, settings = workbench
    project = create_project(api, "Claim retry")
    paper = import_pdf(api, project, "claim.pdf", make_pdf(["We propose a sparse retrieval method."]))
    run = enqueue(api, project, [paper["id"]], skill="paper_review")
    path = f"{PROJECTS}/{project}/runs/{run['id']}"
    delays = []

    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Offline claim should avoid HTTP"))) as client:
        worker = Worker(settings, client=client, parallelism=1)
        connect = worker.library.db.connect

        @contextmanager
        def fail_fast_connection():
            with connect() as connection:
                connection.execute("PRAGMA busy_timeout = 0")
                yield connection

        monkeypatch.setattr(worker.library.db, "connect", fail_fast_connection)
        with connect() as writer:
            writer.execute("BEGIN IMMEDIATE")

            def release_after_busy(delay):
                delays.append(delay)
                writer.commit()

            monkeypatch.setattr(runtime, "sleep", release_after_busy)
            try:
                assert worker.once()
            finally:
                worker.close()

    assert len(delays) == 1
    assert api.get(path).json()["status"] == "awaiting_review"
    assert [event["type"] for event in trace(api, path)].count("run.started") == 1


def test_sqlite_retry_does_not_retry_non_lock_errors(monkeypatch) -> None:
    def missing_table():
        with sqlite3.connect(":memory:") as connection:
            connection.execute("SELECT * FROM missing_table")

    monkeypatch.setattr(runtime, "sleep", lambda _: pytest.fail("A non-lock error must not retry"))
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        runtime.retry_locked(missing_table)
