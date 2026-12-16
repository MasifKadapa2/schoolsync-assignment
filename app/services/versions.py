"""Reading saved versions."""

from datetime import UTC
from typing import Any

from app.db.repo import TenantRepo
from app.errors import not_found


def _timestamp(value: Any) -> str:
    """ISO 8601 in UTC, whatever the database session's time zone."""
    return value.astimezone(UTC).isoformat()


def list_versions(repo: TenantRepo, dataset: str) -> dict[str, Any]:
    """Oldest first. 404 only when the dataset has neither raw rows nor versions."""
    rows = repo.list_versions(dataset)
    if not rows and not repo.dataset_has_rows(dataset):
        raise not_found(f"No dataset {dataset!r} for this school group: it has no raw rows and no versions.")
    return {
        "dataset": dataset,
        "versions": [
            {"version": r["version"], "change_type": r["change_type"], "created_at": _timestamp(r["created_at"])}
            for r in rows
        ],
    }


def get_version(repo: TenantRepo, dataset: str, version: int) -> dict[str, Any]:
    row = repo.get_version(dataset, version)
    if row is None:
        raise not_found(f"Version {version} of dataset {dataset!r} does not exist for this school group.")
    return {
        "dataset": dataset,
        "version": row["version"],
        "change_type": row["change_type"],
        "columns": row["columns"],
        "created_at": _timestamp(row["created_at"]),
    }
