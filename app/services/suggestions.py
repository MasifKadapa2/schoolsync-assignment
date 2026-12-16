"""Checking an AI suggestion against a dataset's raw rows, approving it, and saving versions.

POST /suggestions runs in one transaction:

    1. refuse a tenant_id that differs from the path (422), or a dataset with no raw rows (404)
    2. profile every raw row in the database and run the checks (app/rules/checks.py)
    3. lock the dataset's row, so requests for the same dataset take turns from here on
    4. compare with the latest version (app/rules/changes.py) and decide
    5. save the suggestion, every failing value, and, when approved, a new version, unless the
       design is identical to the latest version, whose number is returned instead

The lock comes after profiling, so a slow profile never holds up other requests for the dataset.

POST /suggestions/{id}/approve locks the suggestion first, then the dataset. Nothing locks them
in the other order, so the two flows can never deadlock each other.
"""

import logging
import time
import uuid
from typing import Any

from app.db.profile import profile_dataset, record_failures
from app.db.repo import TenantRepo
from app.errors import Problem, not_found
from app.rules.changes import Change, classify
from app.rules.checks import CheckResult, decide, evaluate, failed_data_checks
from app.rules.model import Design
from app.rules.validation import design_problems

log = logging.getLogger(__name__)


def run_checks(repo: TenantRepo, dataset: str, design: Design) -> list[CheckResult]:
    """Profile the dataset's raw rows and run every check that applies to the design."""
    profile = profile_dataset(repo.conn, repo.tenant, dataset, design)
    return evaluate(design, profile.columns, profile.table)


def compare_with_latest(repo: TenantRepo, dataset: str, design: Design) -> tuple[dict[str, Any] | None, Change]:
    """Lock the dataset, then classify the change from its latest version. The lock lasts until commit."""
    repo.lock_dataset(dataset)
    latest = repo.latest_version(dataset)
    old = Design.from_dicts(latest["columns"]) if latest else None
    return latest, classify(old, design)


def version_to_save(latest: dict[str, Any] | None, change: Change) -> tuple[int, bool]:
    """(version number, whether it is new). The identical latest version is reused, not copied."""
    if latest is None:
        return 1, True
    if change.identical:
        return latest["version"], False
    return latest["version"] + 1, True


def save_version(
    repo: TenantRepo, dataset: str, version: int, design: Design, change: Change, suggestion_id: uuid.UUID
) -> None:
    if change.kind is None:  # cannot happen: an identical design reuses the latest version
        raise RuntimeError("refusing to save a version identical to the latest one")
    repo.insert_version(dataset, version, design.to_dicts(), design.design_hash(), change.kind, suggestion_id)


def result_body(
    suggestion_id: uuid.UUID, dataset: str, decision: str, version: int | None, change: Change, checks: list
) -> dict[str, Any]:
    return {
        "suggestion_id": str(suggestion_id),
        "dataset": dataset,
        "decision": decision,
        "version": version,
        "change_type": change.kind,
        "checks": [c.to_dict() for c in checks],
    }


def create_suggestion(repo: TenantRepo, submitted: dict[str, Any], design: Design) -> dict[str, Any]:
    """Check a suggestion and record it; save it as a version at once if it is approved."""
    started = time.perf_counter()
    dataset = submitted["dataset"]
    claimed = submitted.get("tenant_id")
    if claimed is not None and claimed != repo.tenant:
        raise Problem(
            422,
            "invalid_suggestion",
            "Invalid suggestion",
            f"tenant_id {claimed!r} does not match the school group in the path ({repo.tenant!r}).",
        )
    if not repo.dataset_has_rows(dataset):
        raise not_found(f"No raw rows for dataset {dataset!r} in this school group.")

    design = design.normalised()
    checks = run_checks(repo, dataset, design)
    latest, change = compare_with_latest(repo, dataset, design)
    decision = decide(checks, change.needs_person)

    suggestion_id = uuid.uuid4()
    version, is_new = version_to_save(latest, change) if decision == "approved" else (None, False)
    result = result_body(suggestion_id, dataset, decision, version, change, checks)
    repo.insert_suggestion(suggestion_id, dataset, submitted, design.to_dicts(), result)
    if is_new:
        save_version(repo, dataset, version, design, change, suggestion_id)
    failures = record_failures(repo.conn, suggestion_id, design, checks)

    log.info(
        "suggestion checked",
        extra={
            "suggestion_id": str(suggestion_id),
            "dataset": dataset,
            "decision": decision,
            "version": version,
            "change_type": change.kind,
            "change_reasons": list(change.reasons),
            "failing_values": failures,
            "ms": round((time.perf_counter() - started) * 1000),
        },
    )
    return result


def parse_id(suggestion_id: str) -> uuid.UUID:
    """A suggestion ID from a path. Anything that is not a UUID cannot exist: 404, not 422."""
    try:
        return uuid.UUID(suggestion_id)
    except ValueError:
        raise not_found(f"No suggestion {suggestion_id!r} for this school group.") from None


def get_suggestion(repo: TenantRepo, suggestion_id: str) -> dict[str, Any]:
    row = repo.get_suggestion(parse_id(suggestion_id))
    if row is None:
        raise not_found(f"No suggestion {suggestion_id!r} for this school group.")
    return row["result"]


def approve_suggestion(
    repo: TenantRepo, suggestion_id: str, overrides: list[dict[str, Any]], approved_by: str | None
) -> dict[str, Any]:
    """A person approves a needs_review suggestion, optionally changing columns. One transaction.

    The person's changes are merged by source_name and the checks run again. Data checks must
    now pass; judgement checks and changes that need a person are accepted by this approval.
    Any refusal raises before anything is written, and the request's transaction is rolled
    back, so a refused approval leaves the suggestion and its failing values as they were.
    """
    started = time.perf_counter()
    sid = parse_id(suggestion_id)
    row = repo.get_suggestion(sid, lock=True)  # two approvals of one suggestion take turns
    if row is None:
        raise not_found(f"No suggestion {suggestion_id!r} for this school group.")
    if row["decision"] == "approved":
        raise Problem(
            409,
            "already_approved",
            "Suggestion already approved",
            f"This suggestion was already approved as version {row['version']}.",
            version=row["version"],
        )
    if row["decision"] != "needs_review":
        raise Problem(
            409,
            "not_reviewable",
            "Suggestion cannot be approved",
            "A rejected suggestion names a column that is in none of the dataset's raw rows, and an approval"
            " cannot change that. Send a new suggestion instead.",
        )

    dataset = row["dataset"]
    try:
        design = Design.from_dicts(row["design"]).with_overrides(overrides)
    except ValueError as exc:
        raise Problem(422, "invalid_approval", "Invalid approval", str(exc)) from None
    problems = design_problems(design)
    if problems:
        raise Problem(422, "invalid_approval", "Invalid approval", " ".join(problems))

    design = design.normalised()
    checks = run_checks(repo, dataset, design)
    latest, change = compare_with_latest(repo, dataset, design)
    failing = failed_data_checks(checks)
    if failing:
        result = result_body(sid, dataset, decide(checks, change.needs_person), None, change, checks)
        names = ", ".join(c.check + (f" ({c.column})" if c.column else "") for c in failing)
        raise Problem(
            409,
            "checks_failed",
            "Data checks still fail",
            f"An approval cannot accept failing data checks: {names}. Fix the columns and approve again.",
            result=result,
        )

    version, is_new = version_to_save(latest, change)
    result = result_body(sid, dataset, "approved", version, change, checks)
    repo.approve_suggestion(sid, design.to_dicts(), result, approved_by)
    if is_new:
        save_version(repo, dataset, version, design, change, sid)
    repo.clear_failures(sid)
    failures = record_failures(repo.conn, sid, design, checks)

    log.info(
        "suggestion approved",
        extra={
            "suggestion_id": str(sid),
            "dataset": dataset,
            "version": version,
            "change_type": change.kind,
            "change_reasons": list(change.reasons),
            "changed_columns": [o["source_name"] for o in overrides],
            "approved_by": approved_by,
            "failing_values": failures,
            "ms": round((time.perf_counter() - started) * 1000),
        },
    )
    return result
