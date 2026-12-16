"""(Bonus) Activate a version, or roll back to the one active before it, without downtime.

Everything slow happens first, while readers keep reading the active version's tables, which
nothing touches: build the new version if it has no build, then compare it with the active one.
The switch itself is one short transaction holding the dataset's row lock: set active_version, log
it, and point the stable view at the new build. A reader sees the old version or the new one,
never a mix: API reads look up the active version and read it in one snapshot, and their cursors
pin the version a listing started on.

An activation is refused (409) if a row the active version loads would be rejected by the new
one, or if the total of a number column both versions have (same meaning) changes over the rows
both load. Those are the two ways a dashboard's numbers would silently change.
"""

import logging
from collections.abc import Callable
from typing import Any

from app.db.activation import compare_builds, point_view
from app.db.repo import TenantRepo
from app.errors import Problem, not_found
from app.rules.activations import rollback_target
from app.rules.model import Design

log = logging.getLogger(__name__)

BuildNow = Callable[[str, str, int], dict[str, Any]]


def _refuse(detail: str, **extra: Any) -> Problem:
    return Problem(409, "activation_refused", "Activation refused", detail, **extra)


def _switch(repo: TenantRepo, dataset: str, version: int, action: str, expected_active: int | None) -> None:
    """The one short transaction readers notice: everything else happened before it."""
    state = repo.dataset_state(dataset, lock=True)
    if state["active_version"] != expected_active:
        raise Problem(
            409,
            "activation_conflict",
            "Active version changed",
            f"The active version of {dataset!r} changed while this request was checking it. Try again.",
        )
    build = repo.get_build(dataset, version)  # read under the lock: a rebuild cannot swap it now
    repo.set_active(dataset, version, action)
    point_view(repo.conn.cursor(), state["id"], build["rows_table"], Design.from_dicts(build["columns"]))
    log.info(
        "active version switched",
        extra={"dataset": dataset, "action": action, "from_version": expected_active, "to_version": version},
    )


def activate(repo: TenantRepo, dataset: str, version: int, build_now: BuildNow) -> dict[str, Any]:
    if repo.get_version(dataset, version) is None:
        raise not_found(f"Version {version} of dataset {dataset!r} does not exist for this school group.")
    active = repo.dataset_state(dataset)["active_version"]
    if active == version:
        return {"dataset": dataset, "active_version": version}  # already active: nothing to do

    new = repo.get_build(dataset, version)
    if new is None:
        repo.conn.commit()  # hold nothing open while the build runs
        job = build_now(repo.tenant, dataset, version)
        if job["status"] != "succeeded":
            raise _refuse(f"Version {version} could not be built: {job['error']}", job_id=str(job["id"]))
        new = repo.get_build(dataset, version)

    if active is not None:
        old = repo.get_build(dataset, active)
        result = compare_builds(
            repo.conn.cursor(),
            old["rows_table"],
            Design.from_dicts(old["columns"]),
            new["rows_table"],
            Design.from_dicts(new["columns"]),
        )
        if result.rows_lost:
            raise _refuse(
                f"{result.rows_lost} rows that version {active} loads would be rejected by version {version}.",
                rows_lost=result.rows_lost,
                sample_rows=result.lost_samples,
            )
        if result.changed_totals:
            raise _refuse(
                f"Over the rows both versions load, the total of {', '.join(result.changed_totals)} would change.",
                changed_totals=result.changed_totals,
            )

    _switch(repo, dataset, version, "activate", expected_active=active)
    return {"dataset": dataset, "active_version": version}


def rollback(repo: TenantRepo, dataset: str, version: int) -> dict[str, Any]:
    if repo.get_version(dataset, version) is None:
        raise not_found(f"Version {version} of dataset {dataset!r} does not exist for this school group.")
    active = repo.dataset_state(dataset, lock=True)["active_version"]
    if active != version:
        now = f"version {active} is" if active else "no version is"
        raise Problem(409, "not_active", "Version not active", f"Version {version} is not active ({now}).")
    previous = rollback_target(repo.activation_log(dataset))
    if previous is None:
        raise Problem(
            409, "nothing_to_roll_back", "Nothing to roll back to", f"No version was active before version {version}."
        )
    _switch(repo, dataset, previous, "rollback", expected_active=version)
    return {"dataset": dataset, "active_version": previous}
