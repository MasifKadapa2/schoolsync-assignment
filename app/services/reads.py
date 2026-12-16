"""Reading clean rows and rejected values, page by page, and choosing which version to read.

Each page runs in one REPEATABLE READ, read-only transaction, so the builds pointer it looks up
and the table it then reads come from the same snapshot. If a rebuild retired that table and the
janitor dropped it in the moment between the two (only possible after the 5-minute grace period,
so very rare), the page is retried once with a fresh snapshot, which finds the new table.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.pq import TransactionStatus

from app.db import clean
from app.db.repo import TenantRepo
from app.errors import Problem, not_found
from app.rules.cursor import Cursor, InvalidCursor, decode, encode
from app.rules.model import Design


@dataclass(frozen=True)
class Target:
    """A version with a completed build: what a read or a join check looks at."""

    version: int
    rows_table: str
    rejected_table: str
    design: Design


def not_built(dataset: str, version: int | None) -> Problem:
    which = f"Version {version} of dataset {dataset!r}" if version else f"Dataset {dataset!r}"
    return Problem(
        409,
        "not_built",
        "Not built",
        f"{which} has no completed build. Start one with POST /datasets/{dataset}/builds and wait for its job.",
    )


def resolve(repo: TenantRepo, dataset: str, version: int | None) -> Target:
    """The version to read: the one named, else the active one (bonus), else the highest built one.

    404 if the dataset or the named version does not exist; 409 not_built if it has no build.
    Shared by reads and the join check, so both always agree on which version "latest" means.
    """
    if version is not None:
        build = repo.get_build(dataset, version)
        if build is None:
            if repo.get_version(dataset, version) is None:
                raise not_found(f"Version {version} of dataset {dataset!r} does not exist for this school group.")
            raise not_built(dataset, version)
    else:
        build = repo.default_build(dataset)
        if build is None:
            if not repo.dataset_known(dataset):
                raise not_found(f"No dataset {dataset!r} for this school group.")
            raise not_built(dataset, None)
    return Target(build["version"], build["rows_table"], build["rejected_table"], Design.from_dicts(build["columns"]))


def start_snapshot(conn: Connection) -> None:
    """Begin a REPEATABLE READ, read-only transaction: every query until it ends sees one snapshot."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        conn.rollback()  # reads write nothing; start the page's own snapshot
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")


def _page(
    repo: TenantRepo,
    dataset: str,
    version: int | None,
    limit: int,
    token: str | None,
    fetch: Callable[[Connection, Target, int, int], list[dict[str, Any]]],
) -> tuple[Target, list[dict[str, Any]], str | None]:
    after = 0
    if token is not None:
        try:
            cursor = decode(token)
        except InvalidCursor:
            raise Problem(
                422,
                "invalid_cursor",
                "Invalid cursor",
                "Pass next_cursor back exactly as the previous page returned it.",
            ) from None
        if version is not None and version != cursor.version:
            raise Problem(
                422,
                "invalid_cursor",
                "Invalid cursor",
                f"This cursor belongs to version {cursor.version}, not version {version}. Leave out version, or"
                " start again without a cursor.",
            )
        version, after = cursor.version, cursor.after_seq

    for attempt in (1, 2):
        start_snapshot(repo.conn)
        target = resolve(repo, dataset, version)
        try:
            items = fetch(repo.conn, target, after, limit + 1)  # one extra row shows there is a next page
            break
        except psycopg.errors.UndefinedTable:
            repo.conn.rollback()
            if attempt == 2:
                raise
    has_more = len(items) > limit
    items = items[:limit]
    next_cursor = encode(Cursor(target.version, items[-1]["_seq"])) if has_more else None
    return target, items, next_cursor


def read_rows(repo: TenantRepo, dataset: str, version: int | None, limit: int, cursor: str | None) -> dict[str, Any]:
    def fetch(conn: Connection, target: Target, after: int, n: int) -> list[dict[str, Any]]:
        return clean.rows_page(conn, target.rows_table, target.design, after, n)

    target, items, next_cursor = _page(repo, dataset, version, limit, cursor, fetch)
    return {
        "dataset": dataset,
        "version": target.version,
        "rows": [i["row"] for i in items],
        "next_cursor": next_cursor,
    }


def read_rejected(repo: TenantRepo, dataset: str, version: int, limit: int, cursor: str | None) -> dict[str, Any]:
    def fetch(conn: Connection, target: Target, after: int, n: int) -> list[dict[str, Any]]:
        return clean.rejected_page(conn, target.rejected_table, after, n)

    target, items, next_cursor = _page(repo, dataset, version, limit, cursor, fetch)
    return {
        "dataset": dataset,
        "version": target.version,
        "items": [{k: v for k, v in i.items() if k != "_seq"} for i in items],
        "next_cursor": next_cursor,
    }
