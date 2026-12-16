"""Build the clean table of one version: set-based SQL, one transaction, written to the side.

    1. stage     every raw row once: each column's raw value, typed value and problem (if any)
    2. repeats   among rows with no problem, a typed ID seen on an earlier row is a repeat
    3. rows      a brand-new table clean.b_<id>_rows, filled in reading order (_seq = 1, 2, 3 ...)
    4. rejected  a brand-new table clean.b_<id>_rejected: every bad value, then repeated rows
    5. counts    rows_received must equal rows_loaded + rows_rejected, or everything rolls back
    6. swap      point the version's builds row at the new tables; retire the old ones

Readers find a version's tables through its builds row, which changes only in step 6, at commit.
Until then they keep reading the previous complete build, so they never see a half-built table.
Old tables are not dropped here: a reader that looked up the old pointer a moment ago may still be
reading them. The worker's janitor drops retired tables after a grace period.

Rules (openapi.yaml, POST /builds):
- a value that is empty in a required column (can_be_empty false, or part of the ID) is
  empty_not_allowed; a non-empty value that does not convert is cannot_convert. Every bad value
  is recorded, so one row can have several entries.
- among rows with no bad value, a row whose ID repeats an earlier row's is duplicate_id (once per
  row, column and value null). IDs are compared typed, so integer IDs 0078 and 78 are the same.
  "Earlier" is source_file in byte order (COLLATE "C"), then source_row.
- empty values become NULL; text is stored trimmed; a column in no raw row is simply empty.

Like profiling, source column names only ever travel as bind parameters, and table and column
names come from app/db/names.py.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import psycopg
from psycopg import Connection, Cursor, sql
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from app.db.activation import point_view
from app.db.casting import cast_expression, sql_type
from app.db.names import build_table, clean_column, generated
from app.rules.model import Design

log = logging.getLogger(__name__)

STAGE = sql.SQL("pg_temp.ss_stage")
REPEATS = sql.SQL("pg_temp.ss_repeats")
READING_ORDER = sql.SQL('source_file COLLATE "C", source_row, raw_id')
SORT_MEMORY = "128MB"  # per sort, for this transaction only


@dataclass(frozen=True)
class BuildResult:
    rows_table: str
    rejected_table: str
    rows_received: int
    rows_loaded: int
    rows_rejected: int
    retired: tuple[str, ...]  # the tables of the build this one replaced


class BuildCountsDoNotAddUp(RuntimeError):
    """received != loaded + rejected: the build is rolled back rather than published."""


def _col(prefix: str, index: int) -> sql.Identifier:
    return generated(f"{prefix}{index}")


def _required(design: Design, index: int) -> bool:
    column = design.columns[index]
    return column.part_of_id or not column.can_be_empty


def _text_id(design: Design, index: int) -> bool:
    return design.columns[index].type == "text"


# --- 1. stage ---------------------------------------------------------------------------------


def _create_stage(design: Design) -> sql.Composed:
    columns = [sql.SQL("raw_id bigint, source_file text, source_row integer")]
    for i, column in enumerate(design.columns):
        columns.append(
            sql.SQL("{} text, {} {}, {} text").format(_col("r", i), _col("t", i), sql_type(column.type), _col("q", i))
        )
    columns.append(sql.SQL("bad boolean NOT NULL"))
    return sql.SQL("CREATE TEMP TABLE ss_stage ({}) ON COMMIT DROP").format(sql.SQL(", ").join(columns))


def _fill_stage(design: Design) -> tuple[sql.Composed, dict[str, Any]]:
    """Read and convert every raw row once. OFFSET 0 keeps each level computed once per row."""
    params: dict[str, Any] = {}
    read, convert, judge, names = [], [], [], []
    for i, column in enumerate(design.columns):
        r, v, e, c, t, q = (_col(p, i) for p in ("r", "v", "e", "c", "t", "q"))
        key, empties = f"k{i}", f"empty{i}"
        params[key], params[empties] = column.source_name, list(column.empty_values)
        read.append(
            sql.SQL("r.row_data ->> {key} AS {r}, ss.trim_ws(r.row_data ->> {key}) AS {v}").format(
                key=sql.Placeholder(key), r=r, v=v
            )
        )
        convert.append(
            sql.SQL("ss.is_empty({v}, {empties}::text[]) AS {e}, {cast} AS {c}").format(
                v=v, empties=sql.Placeholder(empties), e=e, cast=cast_expression(v, column.type, column.format), c=c
            )
        )
        empty_reason = sql.Literal("empty_not_allowed") if _required(design, i) else sql.NULL
        judge.append(
            sql.SQL(
                "{r}, CASE WHEN {e} THEN NULL ELSE {c} END AS {t},"
                " CASE WHEN {e} THEN {empty_reason} WHEN {c} IS NULL THEN 'cannot_convert' END AS {q}"
            ).format(r=r, e=e, c=c, t=t, q=q, empty_reason=empty_reason)
        )
        names += [r, t, q]
    bad = sql.SQL(" OR ").join(sql.SQL("{} IS NOT NULL").format(_col("q", i)) for i in range(len(design.columns)))
    query = sql.SQL(
        "INSERT INTO {stage} (raw_id, source_file, source_row, {names}, bad)"
        " SELECT raw_id, source_file, source_row, {names}, {bad} FROM ("
        "  SELECT raw_id, source_file, source_row, {judge} FROM ("
        "   SELECT raw.*, {convert} FROM ("
        "    SELECT r.id AS raw_id, r.source_file, r.source_row, {read}"
        "    FROM raw_records r WHERE r.tenant_id = %(tenant)s AND r.dataset = %(dataset)s"
        "    OFFSET 0"
        "   ) raw OFFSET 0"
        "  ) converted OFFSET 0"
        " ) judged"
    ).format(
        stage=STAGE,
        names=sql.SQL(", ").join(names),
        bad=bad,
        judge=sql.SQL(", ").join(judge),
        convert=sql.SQL(", ").join(convert),
        read=sql.SQL(", ").join(read),
    )
    return query, params


# --- 2. repeated IDs ----------------------------------------------------------------------------


def _find_repeats(design: Design) -> sql.Composed:
    ids = [
        sql.SQL('{} COLLATE "C"').format(_col("t", i)) if _text_id(design, i) else _col("t", i)
        for i, c in enumerate(design.columns)
        if c.part_of_id
    ]
    return sql.SQL(
        "CREATE TEMP TABLE ss_repeats ON COMMIT DROP AS"
        " SELECT raw_id, source_file, source_row FROM ("
        "  SELECT raw_id, source_file, source_row,"
        "   row_number() OVER (PARTITION BY {ids} ORDER BY {order}) AS rn"
        "  FROM {stage} WHERE NOT bad"
        " ) ranked WHERE rn > 1"
    ).format(ids=sql.SQL(", ").join(ids), order=READING_ORDER, stage=STAGE)


# --- 3. and 4. the new tables -------------------------------------------------------------------


def _create_rows_table(design: Design, table: sql.Composable) -> sql.Composed:
    columns = [
        sql.SQL("_seq bigint NOT NULL, _raw_id bigint NOT NULL, source_file text NOT NULL, source_row integer NOT NULL")
    ]
    for column in design.columns:
        columns.append(sql.SQL("{} {}").format(clean_column(column.meaning), sql_type(column.type)))
    return sql.SQL("CREATE TABLE {} ({})").format(table, sql.SQL(", ").join(columns))


def _fill_rows_table(design: Design, table: sql.Composable) -> sql.Composed:
    meanings = [clean_column(c.meaning) for c in design.columns]
    typed = [_col("t", i) for i in range(len(design.columns))]
    return sql.SQL(
        "INSERT INTO {table} (_seq, _raw_id, source_file, source_row, {meanings})"
        " SELECT row_number() OVER (ORDER BY {order}), raw_id, source_file, source_row, {typed}"
        " FROM {stage} s WHERE NOT bad AND NOT EXISTS (SELECT 1 FROM {repeats} d WHERE d.raw_id = s.raw_id)"
    ).format(
        table=table,
        meanings=sql.SQL(", ").join(meanings),
        order=READING_ORDER,
        typed=sql.SQL(", ").join(typed),
        stage=STAGE,
        repeats=REPEATS,
    )


def _create_rejected_table(table: sql.Composable) -> sql.Composed:
    return sql.SQL(
        "CREATE TABLE {} (_seq bigint NOT NULL, source_file text NOT NULL, source_row integer NOT NULL,"
        ' "column" text, value text, reason text NOT NULL'
        " CHECK (reason IN ('cannot_convert', 'empty_not_allowed', 'duplicate_id')))"
    ).format(table)


def _fill_rejected_table(design: Design, table: sql.Composable) -> tuple[sql.Composed, dict[str, Any]]:
    """Every bad value, then every repeated row, numbered in source_file, source_row, column order."""
    values = sql.SQL(", ").join(
        sql.SQL("({key}::text, s.{r}, s.{q})").format(key=sql.Placeholder(f"k{i}"), r=_col("r", i), q=_col("q", i))
        for i in range(len(design.columns))
    )
    query = sql.SQL(
        'INSERT INTO {table} (_seq, source_file, source_row, "column", value, reason)'
        ' SELECT row_number() OVER (ORDER BY source_file COLLATE "C", source_row, col COLLATE "C" NULLS LAST, raw_id),'
        "  source_file, source_row, col, val, reason FROM ("
        "   SELECT s.raw_id, s.source_file, s.source_row, x.col, x.val, x.reason"
        "   FROM {stage} s CROSS JOIN LATERAL (VALUES {values}) AS x(col, val, reason)"
        "   WHERE s.bad AND x.reason IS NOT NULL"
        "   UNION ALL"
        "   SELECT raw_id, source_file, source_row, NULL, NULL, 'duplicate_id' FROM {repeats}"
        " ) problems"
    ).format(table=table, values=values, stage=STAGE, repeats=REPEATS)
    return query, {f"k{i}": c.source_name for i, c in enumerate(design.columns)}


# --- the whole build ----------------------------------------------------------------------------


def new_table_names() -> tuple[str, str]:
    """Names for a new build's tables, from a random ID: never from client data, never reused."""
    build_id = uuid.uuid4().hex[:12]
    return f"b_{build_id}_rows", f"b_{build_id}_rejected"


def build_version(
    conn: Connection,
    tenant: str,
    dataset: str,
    version: int,
    design: Design,
    job_id: uuid.UUID,
    on_received: Callable[[int], None] | None = None,
) -> BuildResult:
    """Build one version's clean tables and publish them. Call inside a transaction; commit publishes.

    on_received, if given, is called with rows_received as soon as staging finishes (job progress).
    """
    if conn.info.transaction_status == TransactionStatus.IDLE and conn.autocommit:
        raise RuntimeError("build_version must run inside a transaction: the swap is only atomic there")
    cur = conn.cursor(row_factory=tuple_row)
    # Two builds of the same version take turns; builds of other versions run side by side.
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"build/{tenant}/{dataset}/{version}",))
    cur.execute(sql.SQL("SET LOCAL work_mem = {}").format(sql.Literal(SORT_MEMORY)))

    cur.execute(_create_stage(design))
    fill, params = _fill_stage(design)
    received = cur.execute(fill, params | {"tenant": tenant, "dataset": dataset}).rowcount
    if on_received is not None:
        on_received(received)

    if design.id_columns:
        cur.execute(_find_repeats(design))
    else:
        cur.execute("CREATE TEMP TABLE ss_repeats (raw_id bigint, source_file text, source_row integer) ON COMMIT DROP")

    rows_name, rejected_name = new_table_names()
    rows_table, rejected_table = build_table(rows_name), build_table(rejected_name)
    cur.execute(_create_rows_table(design, rows_table))
    loaded = cur.execute(_fill_rows_table(design, rows_table)).rowcount
    cur.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY (_seq)").format(rows_table))
    cur.execute(_create_rejected_table(rejected_table))
    fill, params = _fill_rejected_table(design, rejected_table)
    cur.execute(fill, params)
    cur.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY (_seq)").format(rejected_table))

    bad_rows, repeated_rows = cur.execute(
        sql.SQL("SELECT count(*) FILTER (WHERE bad), (SELECT count(*) FROM {repeats}) FROM {stage}").format(
            repeats=REPEATS, stage=STAGE
        )
    ).fetchone()
    rejected = bad_rows + repeated_rows
    if received != loaded + rejected:
        raise BuildCountsDoNotAddUp(f"received {received} != loaded {loaded} + rejected {rejected}")

    cur.execute(sql.SQL("ANALYZE {}").format(rows_table))
    result = BuildResult(rows_name, rejected_name, received, loaded, rejected, retired=())
    result = _swap(cur, tenant, dataset, version, design, job_id, result)
    log.info(
        "build written",
        extra={
            "dataset": dataset,
            "version": version,
            "job_id": str(job_id),
            "rows_table": rows_name,
            "rows_received": received,
            "rows_loaded": loaded,
            "rows_rejected": rejected,
            "retired": list(result.retired),
        },
    )
    return result


def _swap(
    cur: Cursor[tuple[Any, ...]],
    tenant: str,
    dataset: str,
    version: int,
    design: Design,
    job_id: uuid.UUID,
    build: BuildResult,
) -> BuildResult:
    """Point the version at the new tables and retire the old ones; visible to readers at commit.

    The dataset's row is locked first, as activation does before it switches: so a rebuild of the
    active version and an activation take turns, and the stable view always reads the version's
    current tables, never retired ones.
    """
    dataset_id, active_version = cur.execute(
        "SELECT id, active_version FROM datasets WHERE tenant_id = %s AND dataset = %s FOR UPDATE", (tenant, dataset)
    ).fetchone()
    old = cur.execute(
        "SELECT rows_table, rejected_table FROM builds WHERE tenant_id = %s AND dataset = %s AND version = %s"
        " FOR UPDATE",
        (tenant, dataset, version),
    ).fetchone()
    cur.execute(
        "INSERT INTO builds (tenant_id, dataset, version, job_id, rows_table, rejected_table, rows_received,"
        " rows_loaded, rows_rejected) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (tenant_id, dataset, version) DO UPDATE SET job_id = EXCLUDED.job_id,"
        " rows_table = EXCLUDED.rows_table, rejected_table = EXCLUDED.rejected_table,"
        " rows_received = EXCLUDED.rows_received, rows_loaded = EXCLUDED.rows_loaded,"
        " rows_rejected = EXCLUDED.rows_rejected, built_at = now()",
        (
            tenant,
            dataset,
            version,
            job_id,
            build.rows_table,
            build.rejected_table,
            build.rows_received,
            build.rows_loaded,
            build.rows_rejected,
        ),
    )
    if active_version == version:
        point_view(cur, dataset_id, build.rows_table, design)
    if old is None:
        return build
    cur.executemany("INSERT INTO retired_tables (table_name) VALUES (%s)", [(name,) for name in old])
    return replace(build, retired=tuple(old))


def drop_retired(conn: Connection, grace_seconds: int) -> list[str]:
    """Drop clean tables retired more than grace_seconds ago (the janitor). Returns their names.

    The grace period lets a reader that looked up the old pointer just before a swap finish its
    query. One table per transaction, claimed with SKIP LOCKED, so several janitors never collide.
    A table still in use (by a builds row or a view) is left alone and logged, never forced.
    """
    dropped: list[str] = []
    kept: list[str] = []
    cur = conn.cursor(row_factory=tuple_row)
    while True:
        with conn.transaction():
            row = cur.execute(
                "SELECT table_name FROM retired_tables r"
                " WHERE retired_at < now() - make_interval(secs => %s) AND table_name <> ALL(%s)"
                " AND NOT EXISTS (SELECT 1 FROM builds b WHERE r.table_name IN (b.rows_table, b.rejected_table))"
                " ORDER BY retired_at FOR UPDATE SKIP LOCKED LIMIT 1",
                (grace_seconds, kept),
            ).fetchone()
            if row is None:
                return dropped
            name = row[0]
            try:
                with conn.transaction():  # a savepoint: a refused drop leaves the claim intact
                    cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(build_table(name)))
            except psycopg.errors.DependentObjectsStillExist:
                log.warning("retired table still in use; not dropped", extra={"table": name})
                kept.append(name)
                continue
            cur.execute("DELETE FROM retired_tables WHERE table_name = %s", (name,))
        dropped.append(name)
