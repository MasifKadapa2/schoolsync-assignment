"""Starting builds and reading their jobs."""

import logging
import uuid
from collections.abc import Callable
from typing import Any

from app.db import queue
from app.db.repo import TenantRepo
from app.errors import not_found

log = logging.getLogger(__name__)


def start_build(repo: TenantRepo, dataset: str, version: int, wake: Callable[[], None]) -> dict[str, Any]:
    """Queue a build of an existing version and return its job ID (the build runs in the background)."""
    if repo.get_version(dataset, version) is None:
        raise not_found(f"Version {version} of dataset {dataset!r} does not exist for this school group.")
    job_id = queue.enqueue(repo.conn, repo.tenant, dataset, version)
    # Commit before waking a worker, or it could look before the job is visible to it.
    repo.conn.commit()
    wake()
    log.info("build queued", extra={"job_id": str(job_id), "dataset": dataset, "version": version})
    return {"job_id": str(job_id)}


def get_job(repo: TenantRepo, job_id: str) -> dict[str, Any]:
    missing = not_found(f"No build job {job_id!r} for this school group.")
    try:
        parsed = uuid.UUID(job_id)
    except ValueError:
        raise missing from None
    job = queue.get(repo.conn, repo.tenant, parsed)
    if job is None:
        raise missing
    return {
        "job_id": str(job["id"]),
        "dataset": job["dataset"],
        "version": job["version"],
        "status": job["status"],
        "rows_received": job["rows_received"],
        "rows_loaded": job["rows_loaded"],
        "rows_rejected": job["rows_rejected"],
        "error": job["error"],
    }
