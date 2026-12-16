"""SQL for the bonus: comparing two builds, and pointing a dataset's stable view at its active one.

Readers of the API find the active version through datasets.active_version. Dashboards that read
SQL directly use the view clean.ds_<dataset id>_active. Both change in one transaction, so every
reader sees the old version or the new one, never a mix and never nothing: PostgreSQL DDL is
transactional, so another session sees the old view until the switch commits. The view is dropped
and created rather than replaced, because CREATE OR REPLACE VIEW cannot change a column's type
(integer marks becoming decimal is exactly the change this exists for).
"""

from dataclasses import dataclass
from typing import Any

from psycopg import Cursor, sql

from app.db.names import active_view, build_table, clean_column
from app.rules.model import Design

NUMERIC_TYPES = ("integer", "decimal")


@dataclass(frozen=True)
class Comparison:
    rows_lost: int  # rows the active build loads that the new build rejects
    lost_samples: list[dict[str, Any]]  # up to 10 of them, lowest first
    changed_totals: list[str]  # meanings whose sum differs over rows both builds load


def compare_builds(cur: Cursor, old_table: str, old: Design, new_table: str, new: Design) -> Comparison:
    """Compare two builds of one dataset, matching rows by raw row (_raw_id)."""
    old_tbl, new_tbl = build_table(old_table), build_table(new_table)
    lost_query = sql.SQL(
        "SELECT o.source_file, o.source_row FROM {old} o"
        " WHERE NOT EXISTS (SELECT 1 FROM {new} n WHERE n._raw_id = o._raw_id) ORDER BY o._seq"
    ).format(old=old_tbl, new=new_tbl)
    lost = cur.execute(sql.SQL("SELECT count(*) AS n FROM ({}) l").format(lost_query)).fetchone()["n"]
    samples = cur.execute(sql.SQL("{} LIMIT 10").format(lost_query)).fetchall() if lost else []

    old_types = {c.meaning: c.type for c in old.columns}
    shared = [c.meaning for c in new.columns if c.type in NUMERIC_TYPES and old_types.get(c.meaning) in NUMERIC_TYPES]
    changed: list[str] = []
    if shared:
        # numeric = bigint compares exactly in PostgreSQL, so a total of 78 and one of 78.0 are equal.
        checks = sql.SQL(", ").join(
            sql.SQL("sum(o.{m}) IS DISTINCT FROM sum(n.{m}) AS {alias}").format(
                m=clean_column(meaning), alias=sql.Identifier(meaning)
            )
            for meaning in shared
        )
        differs = cur.execute(
            sql.SQL("SELECT {checks} FROM {old} o JOIN {new} n USING (_raw_id)").format(
                checks=checks, old=old_tbl, new=new_tbl
            )
        ).fetchone()
        changed = [meaning for meaning in shared if differs[meaning]]
    return Comparison(lost, samples, changed)


def point_view(cur: Cursor, dataset_id: int, rows_table: str, design: Design) -> None:
    """Make clean.ds_<id>_active read the given build. Call inside the switching transaction."""
    view = active_view(dataset_id)
    columns = [sql.SQL("source_file"), sql.SQL("source_row")] + [clean_column(c.meaning) for c in design.columns]
    cur.execute(sql.SQL("DROP VIEW IF EXISTS {}").format(view))
    cur.execute(
        sql.SQL("CREATE VIEW {view} AS SELECT {columns} FROM {table}").format(
            view=view, columns=sql.SQL(", ").join(columns), table=build_table(rows_table)
        )
    )
