"""POST /joins/check: measure a join between two clean tables and judge it (app/rules/joins.py)."""

from typing import Any

import psycopg

from app.db import clean
from app.db.repo import TenantRepo
from app.errors import Problem
from app.rules.joins import JoinSide, judge
from app.rules.model import Column
from app.services.reads import Target, resolve, start_snapshot


def _column(target: Target, side: str, dataset: str, meaning: str) -> Column:
    for column in target.design.columns:
        if column.meaning == meaning:
            return column
    raise Problem(
        422,
        "invalid_join",
        "Invalid join",
        f"The {side} side: version {target.version} of {dataset!r} has no column meaning {meaning!r}.",
    )


def check_join(repo: TenantRepo, left: JoinSide, right: JoinSide) -> dict[str, Any]:
    """Both sides are resolved and measured in one snapshot (retried once if a table was just dropped)."""
    for attempt in (1, 2):
        start_snapshot(repo.conn)
        targets = resolve(repo, left.dataset, left.version), resolve(repo, right.dataset, right.version)
        columns = (
            _column(targets[0], "left", left.dataset, left.column),
            _column(targets[1], "right", right.dataset, right.column),
        )
        if columns[0].type != columns[1].type:
            raise Problem(
                422,
                "invalid_join",
                "Invalid join",
                f"The columns have different types ({left.column} is {columns[0].type}, {right.column} is"
                f" {columns[1].type}), so their values can never be compared.",
            )
        try:
            stats = clean.join_stats(repo.conn, targets[0].rows_table, left.column, targets[1].rows_table, right.column)
            break
        except psycopg.errors.UndefinedTable:
            repo.conn.rollback()
            if attempt == 2:
                raise
    return judge(stats).to_dict()
