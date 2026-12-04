from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Thread
from time import sleep, time
from typing import TypeVar

from .db import WorkbenchDatabase

HEARTBEAT_INTERVAL = 5.0
HEARTBEAT_TTL = 20.0
logger = logging.getLogger(__name__)
_Result = TypeVar("_Result")


def is_database_locked(error: sqlite3.OperationalError) -> bool:
    primary_code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return primary_code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}


def retry_locked(operation: Callable[[], _Result]) -> _Result:
    for delay in (0.1, 0.25):
        try:
            return operation()
        except sqlite3.OperationalError as error:
            if not is_database_locked(error):
                raise
            sleep(delay)
    return operation()


def readiness(db: WorkbenchDatabase) -> tuple[bool, int, int]:
    with db.connect() as connection:
        row = connection.execute(
            """
            SELECT EXISTS(SELECT 1 FROM workbench_worker_heartbeats WHERE last_seen >= ?) AS worker_ready,
                   (SELECT count(*) FROM research_runs r LEFT JOIN deep_research_jobs d ON d.run_id = r.id
                    LEFT JOIN hypothesis_jobs h ON h.run_id = r.id
                    WHERE r.status = 'queued' AND coalesce(d.control, h.control, 'active') = 'active') AS queued,
                   (SELECT count(*) FROM research_runs WHERE status = 'running') AS running
            """,
            (time() - HEARTBEAT_TTL,),
        ).fetchone()
    return bool(row["worker_ready"]), row["queued"], row["running"]


@contextmanager
def worker_heartbeat(db: WorkbenchDatabase, owner: str) -> Iterator[None]:
    def touch() -> None:
        with db.connect() as connection:
            now = time()
            connection.execute("DELETE FROM workbench_worker_heartbeats WHERE last_seen < ?", (now - HEARTBEAT_TTL,))
            connection.execute(
                """
                INSERT INTO workbench_worker_heartbeats (owner, last_seen) VALUES (?, ?)
                ON CONFLICT(owner) DO UPDATE SET last_seen = excluded.last_seen
                """,
                (owner, now),
            )

    stopped = Event()

    def keep_alive() -> None:
        while not stopped.wait(HEARTBEAT_INTERVAL):
            try:
                touch()
            except sqlite3.Error:
                logger.warning("Worker heartbeat write failed", exc_info=True)

    retry_locked(touch)
    thread = Thread(target=keep_alive, name="workbench-worker-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()
        try:
            with db.connect() as connection:
                connection.execute("DELETE FROM workbench_worker_heartbeats WHERE owner = ?", (owner,))
        except sqlite3.Error:
            logger.warning("Worker heartbeat cleanup failed", exc_info=True)
