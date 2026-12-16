"""Build workers: threads in the service process that take jobs from the queue and run them.

    BUILD_WORKERS threads   each claims one queued job at a time (SKIP LOCKED) and runs the build on
                            its own database connection, with a longer statement timeout than API
                            requests get. Status and progress go through a second, autocommit
                            connection, so they are visible while the build transaction is open.
    one housekeeping thread sends heartbeats for running jobs, requeues jobs whose worker died
                            (their heartbeat went quiet), and drops retired clean tables after
                            their grace period (the janitor).

POST /builds commits its job and calls wake(), so an idle worker starts at once; otherwise idle
workers look every job_poll_seconds. Nothing here needs a separate service: the queue is a table.

If the process stops mid-build, the build's transaction rolls back (nothing half-built is ever
visible), its job stays `running`, and once its heartbeat is stale the next housekeeping pass, in
this or any other process, puts it back in the queue.
"""

import logging
import threading
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from app.config import Settings
from app.db import queue
from app.db.builder import build_version, drop_retired
from app.logging import tenant_var
from app.rules.model import Design

log = logging.getLogger(__name__)

RECONNECT_SECONDS = 5.0  # after losing the database, wait this long before trying again


class BuildWorkers:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []
        self._running: set[UUID] = set()
        self._running_lock = threading.Lock()

    # --- lifecycle ----------------------------------------------------------------------------

    def start(self) -> None:
        for n in range(self.settings.build_workers):
            self._spawn(f"build-worker-{n + 1}", self._work)
        self._spawn("build-housekeeping", self._housekeep)
        log.info("build workers started", extra={"workers": self.settings.build_workers})

    def stop(self, timeout: float = 30.0) -> None:
        """Ask every thread to finish its current job and wait for them (up to timeout seconds)."""
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout)
        unfinished = [t.name for t in self._threads if t.is_alive()]
        if unfinished:
            log.warning("build workers still running at shutdown", extra={"threads": unfinished})
        self._threads.clear()

    def wake(self) -> None:
        """A job was just queued: idle workers look now instead of at their next poll."""
        self._wake.set()

    def build_now(self, tenant: str, dataset: str, version: int) -> dict[str, Any]:
        """Build a version in the calling thread (activation needs it before it can switch).

        The job is recorded like any other, already running, so it shows on GET /jobs/{id} and the
        housekeeping thread keeps its heartbeat fresh. Returns the finished job.
        """
        with self._connect(self.settings.statement_timeout_seconds, autocommit=True) as status_conn:
            job = queue.start_now(status_conn, tenant, dataset, version)
            self._run(status_conn, job)
            return queue.get(status_conn, tenant, job["id"])

    def _spawn(self, name: str, target: Callable[[], None]) -> None:
        # Daemon threads never keep the process alive. A build cut short by exit simply rolls
        # back, and its job is requeued once its heartbeat is stale.
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        self._threads.append(thread)

    def _connect(self, statement_timeout_seconds: int, autocommit: bool) -> psycopg.Connection:
        return psycopg.connect(
            self.settings.database_url,
            autocommit=autocommit,
            row_factory=dict_row,
            application_name="schoolsync-worker",
            options=f"-c statement_timeout={statement_timeout_seconds * 1000}",
        )

    # --- workers ------------------------------------------------------------------------------

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                with self._connect(self.settings.statement_timeout_seconds, autocommit=True) as status_conn:
                    while not self._stop.is_set():
                        job = queue.claim(status_conn)
                        if job is None:
                            self._wake.wait(self.settings.job_poll_seconds)
                            self._wake.clear()
                            continue
                        self._run(status_conn, job)
            except Exception:  # a lost database, or anything unexpected: never let the thread die
                log.exception("build worker error; reconnecting")
                self._stop.wait(RECONNECT_SECONDS)

    def _run(self, status_conn: psycopg.Connection, job: dict[str, Any]) -> None:
        job_id, tenant, dataset, version = job["id"], job["tenant_id"], job["dataset"], job["version"]
        context = {"job_id": str(job_id), "dataset": dataset, "version": version, "attempt": job["attempts"]}
        token = tenant_var.set(tenant)
        with self._running_lock:
            self._running.add(job_id)
        try:
            log.info("build started", extra=context)
            result = self._build(status_conn, job_id, tenant, dataset, version)
        except Exception as exc:
            # The build transaction rolled back, so nothing it wrote is visible. The person who
            # asked sees why on GET /jobs/{id}; the full stack trace goes to the log.
            log.exception("build failed", extra=context)
            queue.fail(status_conn, job_id, _describe(exc))
        else:
            queue.succeed(status_conn, job_id, result.rows_received, result.rows_loaded, result.rows_rejected)
            log.info("build succeeded", extra=context | {"rows_loaded": result.rows_loaded})
        finally:
            with self._running_lock:
                self._running.discard(job_id)
            tenant_var.reset(token)

    def _build(self, status_conn: psycopg.Connection, job_id: UUID, tenant: str, dataset: str, version: int):
        conn = self._connect(self.settings.build_statement_timeout_seconds, autocommit=False)
        with conn, conn.transaction():
            row = conn.execute(
                "SELECT columns FROM dataset_versions WHERE tenant_id = %s AND dataset = %s AND version = %s",
                (tenant, dataset, version),
            ).fetchone()
            if row is None:
                raise LookupError(f"version {version} of {dataset!r} does not exist")
            return build_version(
                conn,
                tenant,
                dataset,
                version,
                Design.from_dicts(row["columns"]),
                job_id,
                on_received=lambda n: queue.set_received(status_conn, job_id, n),
            )

    # --- housekeeping -------------------------------------------------------------------------

    def _housekeep(self) -> None:
        while not self._stop.is_set():
            try:
                with self._connect(self.settings.statement_timeout_seconds, autocommit=True) as conn:
                    while not self._stop.is_set():
                        self._housekeeping_pass(conn)
                        self._stop.wait(self.settings.housekeeping_seconds)
            except Exception:  # a lost database, or anything unexpected: never let the thread die
                log.exception("build housekeeping error; reconnecting")
                self._stop.wait(RECONNECT_SECONDS)

    def _housekeeping_pass(self, conn: psycopg.Connection) -> None:
        with self._running_lock:
            running = list(self._running)
        queue.heartbeat(conn, running)
        for job in queue.recover_stale(conn, self.settings.stale_job_seconds):
            log.warning(
                "build job lost its worker",
                extra={"job_id": str(job["id"]), "dataset": job["dataset"], "now": job["status"]},
            )
            if job["status"] == "queued":
                self.wake()
        dropped = drop_retired(conn, self.settings.retired_table_grace_seconds)
        if dropped:
            log.info("retired clean tables dropped", extra={"tables": dropped})


def _describe(exc: Exception) -> str:
    """A short, readable reason for GET /jobs/{id}."""
    if isinstance(exc, psycopg.errors.QueryCanceled):
        return "the build took longer than the time limit for one step and was stopped"
    message = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return f"build failed: {message}"[:500]
