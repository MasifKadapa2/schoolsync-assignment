"""Measure a dataset's raw rows for a suggestion's checks, in one pass, inside the database.

One INSERT ... SELECT reads every raw row once and stores, per row, each column's trimmed value
and flags (present, empty, fails to convert, leading zero, converted, ambiguous, repeated ID). Counting, the
sample rows and the list of failing values then come from that temporary table. The rules in
app/rules/checks.py judge the counts; nothing here decides anything.

Source column names reach SQL only as query parameters (row_data ->> %s): a column called
`marks; DROP TABLE raw_records` is just a JSON key that matches nothing.

"Lowest" and "earlier" rows order by source_file in byte order (COLLATE "C"), then source_row,
then raw id, so results never depend on the database's locale.

Call inside a transaction: the temporary table lives until it commits.
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection, sql
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from app.db.casting import cast_expression, swapped_format
from app.db.names import generated
from app.rules.checks import (
    SAMPLE_LIMIT,
    CheckResult,
    ColumnStats,
    SampleRow,
    TableStats,
    has_date_ambiguous,
    has_leading_zeros,
    has_not_empty,
    has_type_cast,
)
from app.rules.model import Design

TABLE = sql.SQL("pg_temp.ss_profile")
ROW_ORDER = sql.SQL('source_file COLLATE "C", source_row, id')
LEADING_ZERO = r"^[+-]?0[0-9]"  # 000123, 07.5, -012; not 0 or 0.5
SORT_MEMORY = "64MB"  # per sort, for this transaction only


@dataclass(frozen=True)
class Profile:
    columns: dict[str, ColumnStats]
    table: TableStats


def _col(prefix: str, index: int) -> sql.Identifier:
    return generated(f"{prefix}{index}")


def _flags(design: Design) -> list[tuple[str, str, str | None]]:
    """(temp column, check it counts, source column) for every flag that a check uses."""
    flags: list[tuple[str, str, str | None]] = []
    for i, column in enumerate(design.columns):
        if has_type_cast(column):
            flags.append((f"f{i}", "type_cast", column.source_name))
        if has_leading_zeros(column):
            flags.append((f"z{i}", "leading_zeros", column.source_name))
        if has_date_ambiguous(column):
            flags.append((f"a{i}", "date_ambiguous", column.source_name))
        if has_not_empty(column):
            flags.append((f"e{i}", "not_empty", column.source_name))
    if design.id_columns:
        flags += [("id_empty", "id_not_empty", None), ("id_repeat", "id_unique", None)]
    return flags


def _create_table(design: Design) -> sql.Composed:
    columns = [sql.SQL("id bigint, source_file text, source_row integer")]
    for i, column in enumerate(design.columns):
        columns.append(sql.SQL("{} boolean, {} text, {} boolean").format(_col("p", i), _col("v", i), _col("e", i)))
        if has_type_cast(column):
            columns.append(sql.SQL("{} boolean").format(_col("f", i)))
        if has_leading_zeros(column):
            columns.append(sql.SQL("{} boolean").format(_col("z", i)))
        if has_date_ambiguous(column):
            columns.append(sql.SQL("{} boolean, {} boolean").format(_col("c", i), _col("a", i)))
    columns.append(sql.SQL("id_empty boolean NOT NULL, id_repeat boolean NOT NULL"))
    return sql.SQL("CREATE TEMP TABLE ss_profile ({}) ON COMMIT DROP").format(sql.SQL(", ").join(columns))


def _fill_table(design: Design) -> tuple[sql.Composed, dict[str, Any]]:
    """Read every raw row once and store each column's trimmed value and flags, one row per raw row.

    Three levels, each computed once per row. The innermost reads and trims each JSON value; the
    middle one marks empties and converts; the outer one sets the flags and numbers repeated IDs
    with a window function. OFFSET 0 stops PostgreSQL from merging the levels: merged, it would
    re-read and re-trim the same JSON value for every flag that mentions it (about 40 times a row).
    """
    params: dict[str, Any] = {}
    raw_select, middle_select, names, outer = [], [], [], []
    for i, column in enumerate(design.columns):
        p, v, e, x, y = (_col(prefix, i) for prefix in ("p", "v", "e", "x", "y"))
        key, empties = f"k{i}", f"empty{i}"
        params[key], params[empties] = column.source_name, list(column.empty_values)
        raw_select.append(
            sql.SQL("r.row_data ? {key} AS {p}, ss.trim_ws(r.row_data ->> {key}) AS {v}").format(
                key=sql.Placeholder(key), p=p, v=v
            )
        )
        middle_select.append(
            sql.SQL("ss.is_empty({v}, {empties}::text[]) AS {e}").format(v=v, empties=sql.Placeholder(empties), e=e)
        )
        names += [p, v, e]
        outer += [p, v, e]
        if has_type_cast(column) or has_date_ambiguous(column):
            middle_select.append(sql.SQL("{} AS {}").format(cast_expression(v, column.type, column.format), x))
        if has_type_cast(column):
            names.append(_col("f", i))
            outer.append(sql.SQL("NOT {e} AND {x} IS NULL").format(e=e, x=x))
        if has_leading_zeros(column):
            names.append(_col("z", i))
            outer.append(sql.SQL("NOT {e} AND {v} ~ {pattern}").format(e=e, v=v, pattern=sql.Literal(LEADING_ZERO)))
        if has_date_ambiguous(column):
            swapped = cast_expression(v, "date", swapped_format(column.format))
            middle_select.append(sql.SQL("{} AS {}").format(swapped, y))
            names += [_col("c", i), _col("a", i)]
            outer.append(sql.SQL("NOT {e} AND {x} IS NOT NULL").format(e=e, x=x))
            outer.append(sql.SQL("NOT {e} AND {x} IS NOT NULL AND {y} IS NOT NULL").format(e=e, x=x, y=y))

    id_parts = [i for i, c in enumerate(design.columns) if c.part_of_id]
    id_empty = sql.SQL(" OR ").join(_col("e", i) for i in id_parts) if id_parts else sql.SQL("false")
    names += [sql.Identifier("id_empty"), sql.Identifier("id_repeat")]
    outer.append(id_empty)
    if id_parts:
        # A full ID (trimmed text) seen on an earlier row is a repeat. Rows with an empty ID part
        # sit in their own partitions and never count: id_not_empty reports those. COLLATE "C"
        # groups exactly as before (text equality is byte equality) but sorts much faster.
        ids = sql.SQL(", ").join(sql.SQL('{} COLLATE "C"').format(_col("v", i)) for i in id_parts)
        outer.append(
            sql.SQL(
                "NOT ({id_empty}) AND row_number() OVER (PARTITION BY {id_empty}, {ids} ORDER BY {order}) > 1"
            ).format(id_empty=id_empty, ids=ids, order=ROW_ORDER)
        )
    else:
        outer.append(sql.SQL("false"))

    query = sql.SQL(
        "INSERT INTO {table} (id, source_file, source_row, {names})"
        " SELECT id, source_file, source_row, {outer} FROM ("
        "  SELECT raw.*, {middle_select} FROM ("
        "   SELECT r.id, r.source_file, r.source_row, {raw_select}"
        "   FROM raw_records r WHERE r.tenant_id = %(tenant)s AND r.dataset = %(dataset)s"
        "   OFFSET 0"
        "  ) raw OFFSET 0"
        " ) s"
    ).format(
        table=TABLE,
        names=sql.SQL(", ").join(names),
        outer=sql.SQL(", ").join(outer),
        middle_select=sql.SQL(", ").join(middle_select),
        raw_select=sql.SQL(", ").join(raw_select),
    )
    return query, params


def _counts(design: Design) -> sql.Composed:
    items = [sql.SQL("count(*) AS rows")]
    for i, column in enumerate(design.columns):
        items.append(sql.SQL("coalesce(bool_or({p}), false) AS {p}").format(p=_col("p", i)))
        items.append(sql.SQL("count(*) FILTER (WHERE {e}) AS {e}").format(e=_col("e", i)))
        for prefix, applies in (
            ("f", has_type_cast),
            ("z", has_leading_zeros),
            ("c", has_date_ambiguous),
            ("a", has_date_ambiguous),
        ):
            if applies(column):
                items.append(sql.SQL("count(*) FILTER (WHERE {x}) AS {x}").format(x=_col(prefix, i)))
    items.append(sql.SQL("count(*) FILTER (WHERE id_empty) AS id_empty"))
    items.append(sql.SQL("count(*) FILTER (WHERE id_repeat) AS id_repeat"))
    return sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(items), TABLE)


def _samples(flags: list[str]) -> sql.Composed:
    parts = [
        sql.SQL(
            "(SELECT {name} AS flag, source_file, source_row FROM {table} WHERE {flag} ORDER BY {order} LIMIT {limit})"
        ).format(
            name=sql.Literal(flag),
            table=TABLE,
            flag=generated(flag),
            order=ROW_ORDER,
            limit=sql.Literal(SAMPLE_LIMIT),
        )
        for flag in flags
    ]
    return sql.SQL(" UNION ALL ").join(parts)


def _require_transaction(conn: Connection) -> None:
    if conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE:
        raise RuntimeError("profile_dataset must run inside a transaction (its temporary table lives until commit)")


def profile_dataset(conn: Connection, tenant: str, dataset: str, design: Design) -> Profile:
    """Measure every raw row of the dataset for every check the design needs."""
    _require_transaction(conn)
    cur = conn.cursor(row_factory=dict_row)
    # Numbering repeated IDs sorts every row: give the sort enough memory to stay off disk.
    cur.execute(sql.SQL("SET LOCAL work_mem = {}").format(sql.Literal(SORT_MEMORY)))
    cur.execute("DROP TABLE IF EXISTS pg_temp.ss_profile")  # a second profile in the same transaction
    cur.execute(_create_table(design))
    fill, params = _fill_table(design)
    cur.execute(fill, params | {"tenant": tenant, "dataset": dataset})
    counts = cur.execute(_counts(design)).fetchone()

    flags = _flags(design)
    wanted = [name for name, _, _ in flags if counts[name]]
    samples: dict[str, list[SampleRow]] = defaultdict(list)
    if wanted:
        for row in cur.execute(_samples(wanted)):
            samples[row["flag"]].append(SampleRow(row["source_file"], row["source_row"]))

    columns: dict[str, ColumnStats] = {}
    for i, column in enumerate(design.columns):
        check_samples = {check: tuple(samples[name]) for name, check, src in flags if src == column.source_name}
        columns[column.source_name] = ColumnStats(
            present=counts[f"p{i}"],
            rows=counts["rows"],
            empty=counts[f"e{i}"],
            cast_failed=counts.get(f"f{i}", 0),
            leading_zeros=counts.get(f"z{i}", 0),
            date_checked=counts.get(f"c{i}", 0),
            date_ambiguous=counts.get(f"a{i}", 0),
            samples=check_samples,
        )
    table = TableStats(
        rows=counts["rows"],
        id_empty_rows=counts["id_empty"],
        id_repeats=counts["id_repeat"],
        samples={"id_not_empty": tuple(samples["id_empty"]), "id_unique": tuple(samples["id_repeat"])},
    )
    return Profile(columns, table)


def record_failures(conn: Connection, suggestion_id: UUID, design: Design, checks: list[CheckResult]) -> int:
    """Save every failing value (not only the 10 samples) to check_failures. Returns how many.

    Uses the temporary table from profile_dataset, so call it in the same transaction, after.
    Ambiguous dates are recorded only when date_ambiguous fails: when some dates settle the
    order, the ambiguous ones are not failures.
    """
    failed = {(c.check, c.column) for c in checks if c.failed and (c.check != "date_ambiguous" or not c.passed)}
    index = {c.source_name: i for i, c in enumerate(design.columns)}
    parts = []
    for flag, check, column in _flags(design):
        if (check, column) not in failed:
            continue
        value = _col("v", index[column]) if column is not None else sql.SQL("NULL")
        parts.append(
            sql.SQL(
                "SELECT {check}, {column}::text, source_file, source_row, {value} FROM {table} WHERE {flag}"
            ).format(
                check=sql.Literal(check),
                column=sql.Placeholder(f"c_{flag}"),
                value=value,
                table=TABLE,
                flag=generated(flag),
            )
        )
    if not parts:
        return 0
    params = {f"c_{flag}": column for flag, _, column in _flags(design)} | {"suggestion_id": suggestion_id}
    query = sql.SQL(
        "INSERT INTO check_failures (suggestion_id, check_name, column_name, source_file, source_row, value)"
        " SELECT %(suggestion_id)s, * FROM ({}) f"
    ).format(sql.SQL(" UNION ALL ").join(parts))
    return conn.execute(query, params).rowcount
