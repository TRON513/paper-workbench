from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from threading import Event, Thread
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx

from .config import Settings, get_settings
from .deep_research import DeepResearch

from .harness.model import ModelFailure
from .hypothesis_runs import HypothesisRuns
from .library_store import LibraryStore
from .run_execution import RunExecutor
from .run_store import Lease, LeaseLost, RunStore
from .verification import VerificationUnavailable
from .worker_runtime import is_database_locked, retry_locked, worker_heartbeat

if TYPE_CHECKING:
    from .retrieval import HybridSearch

LEASE_SECONDS = 30
logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, settings: Settings, *, client: httpx.Client, library: LibraryStore | None = None,
                 retrieval: HybridSearch | None = None, parallelism: int = 2,
                 public_client: httpx.Client | None = None):
        self.library = library or LibraryStore(settings.workbench_data_dir)
        self.runs = RunStore(self.library.db)
        self.owner = str(uuid4())
        self.executor = RunExecutor(settings, self.library, self.runs, client, retrieval, parallelism)
        self.deep = DeepResearch(self.library, self.runs)
        self.hypotheses = HypothesisRuns(self.library, self.runs)
        self.public_client = public_client

    def close(self):
        self.executor.close()

    def once(self, after_checkpoint: Callable[[str], None] | None = None) -> bool:
        claimed = retry_locked(lambda: self.runs.claim(self.owner, LEASE_SECONDS))
        if claimed is None:
            return False
        lease, job = claimed
        stopped = Event()
        heartbeat = Thread(target=self._renew, args=(lease, stopped), daemon=True)
        heartbeat.start()
        try:
            if job["is_hypothesis"]:
                profile = json.loads(job["request_json"])["model_profile"]
                self.hypotheses.execute(
                    lease, job, self.executor.models.get(profile), after_checkpoint, public_client=self.public_client,
                )
            elif job["job_kind"] == "deep_research":
                profile = json.loads(job["request_json"])["model_profile"]
                self.deep.execute(lease, job, self.executor.models.get(profile), after_checkpoint)
            else:
                self.executor.execute(lease, job, after_checkpoint)
        except LeaseLost:
            logger.info("Run %s released or cancelled", lease.run_id)
        except ModelFailure as error:
            self._fail(lease, str(error))
        except VerificationUnavailable:
            logger.warning("Run %s could not verify its archived PDF sources", lease.run_id)
            self._fail(lease, "verification_source_unavailable")
        except (ValueError, LookupError) as error:
            logger.warning("Run %s could not use a frozen input (%s)", lease.run_id, type(error).__name__)
            self._fail(lease, "invalid_run_input")
        except Exception as error:
            logger.exception("Execution failed for run %s", lease.run_id)
            self._fail(lease, f"internal_error:{type(error).__name__}")
        finally:
            stopped.set()
            heartbeat.join()
        return True

    def _fail(self, lease: Lease, message: str):
        try:
            retry_locked(lambda: self.runs.fail(lease, message))
        except LeaseLost:
            logger.info("Run %s released or cancelled", lease.run_id)

    def _renew(self, lease: Lease, stopped: Event):
        while not stopped.wait(LEASE_SECONDS / 3):
            try:
                retry_locked(lambda: self.runs.heartbeat(lease, LEASE_SECONDS))
            except LeaseLost:
                return
            except Exception:
                logger.exception("Lease heartbeat failed for %s", lease.run_id)
                return


def main():
    parser = argparse.ArgumentParser(description="Run the durable literature workbench queue.")
    parser.add_argument("--once", action="store_true", help="Process at most one queued item and exit.")
    parser.add_argument("--parallelism", type=int, choices=(1, 2, 3, 4), default=2)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    with httpx.Client(timeout=httpx.Timeout(60, connect=5), trust_env=False) as client:
        worker = Worker(get_settings(), client=client, parallelism=args.parallelism)
        logger.info("Workbench worker ready (%s)", worker.owner)
        try:
            if args.once:
                worker.once()
                return
            with worker_heartbeat(worker.library.db, worker.owner):
                while True:
                    try:
                        if worker.once():
                            continue
                    except sqlite3.OperationalError as error:
                        if not is_database_locked(error):
                            raise
                        logger.warning("The queue database is busy; retrying the worker loop")
                    time.sleep(0.6)
        except KeyboardInterrupt:
            pass
        finally:
            worker.close()


if __name__ == "__main__":
    main()
