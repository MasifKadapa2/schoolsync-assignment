"""The build queue: the build_jobs table, used by worker threads with FOR UPDATE SKIP LOCKED.

A job moves queued -> running -> succeeded | failed. Every function here is one short statement
on an autocommit connection, so a job's status and progress are visible at once, even while
its build transaction is still open on another connection.

SKIP LOCKED makes claiming safe with any number of threads or processes: a worker locks the
oldest queued row and skips rows other workers have locked, so no two workers take one job.
"""

from typing import Any
from uuid import UUID, uuid4

from psycopg import Connection

MAX_ATTEMPTS = 3  # a job whose worker died this many times is failed, not retried again


def enqueue(conn: Connection, tenant: str, dataset: str, version: int) -> UUID:
    job_id = uuid4()
    conn.execute(
        "INSERT INTO build_jobs (id, tenant_id, dataset, version) VALUES (%s, %s, %s, %s)",
        (job_id, tenant, dataset, version),
    )
    return job_id


def start_now(conn: Connection, tenant: str, dataset: str, version: int) -> dict[str, Any]:
    """A job that is running from the start: the caller builds it in its own thread."""
    return conn.execute(
        "INSERT INTO build_jobs (id, tenant_id, dataset, version, status, started_at, heartbeat_at, attempts)"
        " VALUES (%s, %s, %s, %s, 'running', now(), now(), 1)"
        " RETURNING id, tenant_id, dataset, version, attempts",
        (uuid4(), tenant, dataset, version),
    ).fetchone()


def claim(conn: Connection) -> dict[str, Any] | None:
    """Take the oldest queued job, or None. Marks it running and counts the attempt."""
    return conn.execute(
        "UPDATE build_jobs SET status = 'running', started_at = now(), heartbeat_at = now(),"
        " attempts = attempts + 1"
        " WHERE id = (SELECT id FROM build_jobs WHERE status = 'queued'"
        "             ORDER BY created_at, id FOR UPDATE SKIP LOCKED LIMIT 1)"
        " RETURNING id, tenant_id, dataset, version, attempts"
    ).fetchone()


def heartbeat(conn: Connection, job_ids: list[UUID]) -> None:
    """Show these running jobs are still alive."""
    if job_ids:
        conn.execute("UPDATE build_jobs SET heartbeat_at = now() WHERE id = ANY(%s) AND status = 'running'", (job_ids,))


def set_received(conn: Connection, job_id: UUID, rows_received: int) -> None:
    """Progress: the build has staged its rows."""
    conn.execute(
        "UPDATE build_jobs SET rows_received = %s, heartbeat_at = now() WHERE id = %s", (rows_received, job_id)
    )


def succeed(conn: Connection, job_id: UUID, received: int, loaded: int, rejected: int) -> None:
    conn.execute(
        "UPDATE build_jobs SET status = 'succeeded', rows_received = %s, rows_loaded = %s, rows_rejected = %s,"
        " error = NULL, finished_at = now() WHERE id = %s",
        (received, loaded, rejected, job_id),
    )


def fail(conn: Connection, job_id: UUID, error: str) -> None:
    """The build rolled back: nothing it wrote is visible, and the counts are cleared."""
    conn.execute(
        "UPDATE build_jobs SET status = 'failed', error = %s, rows_received = NULL, rows_loaded = NULL,"
        " rows_rejected = NULL, finished_at = now() WHERE id = %s",
        (error, job_id),
    )


def recover_stale(conn: Connection, quiet_seconds: int) -> list[dict[str, Any]]:
    """Running jobs whose heartbeat went quiet (their worker died): requeue, or fail after MAX_ATTEMPTS."""
    return conn.execute(
        "UPDATE build_jobs SET"
        " status = CASE WHEN attempts >= %(max)s THEN 'failed' ELSE 'queued' END,"
        " error = CASE WHEN attempts >= %(max)s"
        "   THEN 'the build stopped ' || attempts || ' times without finishing; not retried again' END,"
        " finished_at = CASE WHEN attempts >= %(max)s THEN now() END,"
        " rows_received = NULL"
        " WHERE status = 'running' AND heartbeat_at < now() - make_interval(secs => %(quiet)s)"
        " RETURNING id, tenant_id, dataset, version, status",
        {"max": MAX_ATTEMPTS, "quiet": quiet_seconds},
    ).fetchall()


def get(conn: Connection, tenant: str, job_id: UUID) -> dict[str, Any] | None:
    return conn.execute(
        "SELECT id, dataset, version, status, rows_received, rows_loaded, rows_rejected, error"
        " FROM build_jobs WHERE id = %s AND tenant_id = %s",
        (job_id, tenant),
    ).fetchone()
