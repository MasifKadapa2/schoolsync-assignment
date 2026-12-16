"""The set-based builder, called directly (the job queue and HTTP routes come later)."""

import json
import time
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from app.db import builder
from app.db.builder import BuildCountsDoNotAddUp, build_version
from app.db.names import build_table
from app.rules.model import Design
from tests.support import new_job, save_version

T = "zz_tenant"


def col(name, meaning, type_="text", empty=False, pid=False, **extra) -> dict:
    return {"source_name": name, "meaning": meaning, "type": type_, "can_be_empty": empty, "part_of_id": pid} | extra


def build(conn, dataset: str, columns: list[dict] | None = None, version: int | None = None, tenant: str = T):
    """Save a version (unless given) and build it in one transaction. Returns the BuildResult."""
    if version is None:
        version = save_version(conn, tenant, dataset, columns)
    stored = conn.execute(
        "SELECT columns FROM dataset_versions WHERE tenant_id = %s AND dataset = %s AND version = %s",
        (tenant, dataset, version),
    ).fetchone()
    job_id = new_job(conn, tenant, dataset, version)
    with conn.transaction():
        return build_version(conn, tenant, dataset, version, Design.from_dicts(stored["columns"]), job_id)


def rows(conn, result) -> list[dict]:
    query = sql.SQL("SELECT * FROM {} ORDER BY _seq").format(build_table(result.rows_table))
    return [{k: v for k, v in r.items() if k != "_raw_id"} for r in conn.execute(query)]


def rejected(conn, result) -> list[tuple]:
    query = sql.SQL('SELECT _seq, source_file, source_row, "column", value, reason FROM {} ORDER BY _seq').format(
        build_table(result.rejected_table)
    )
    return [tuple(r.values()) for r in conn.execute(query)]


def clean_tables(conn) -> set[str]:
    return {r["tablename"] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'clean'")}


def table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL AS found", (f"clean.{name}",)).fetchone()["found"]


CODE = col("Code", "student_id", pid=True)
MARKS = col("Marks", "marks", "integer", empty=True, empty_values=["AB"])
DAY = col("Day", "date", "date", format="DD/MM/YYYY")


# --- what each row becomes ----------------------------------------------------------------------


def test_good_rows_are_typed_trimmed_and_numbered_in_reading_order(conn, add_raw_rows):
    dataset = add_raw_rows(
        T,
        [
            {"Code": " S1 ", "Marks": "78", "Day": "05/07/2026"},
            {"Code": "S2", "Marks": "AB", "Day": "06/07/2026"},  # AB is empty here
            {"Code": "S3", "Marks": " ", "Day": "07/07/2026"},
            {"Code": "S4", "Day": "08/07/2026"},  # Marks missing from the row
        ],
    )
    result = build(conn, dataset, [CODE, MARKS, DAY])

    assert (result.rows_received, result.rows_loaded, result.rows_rejected) == (4, 4, 0)
    loaded = rows(conn, result)
    assert [(r["_seq"], r["source_row"], r["student_id"], r["marks"]) for r in loaded] == [
        (1, 1, "S1", 78),
        (2, 2, "S2", None),
        (3, 3, "S3", None),
        (4, 4, "S4", None),
    ]
    assert str(loaded[0]["date"]) == "2026-07-05"
    assert rejected(conn, result) == []


def test_every_bad_value_is_recorded_with_its_reason(conn, add_raw_rows):
    dataset = add_raw_rows(
        T,
        [
            {"Code": "S1", "Marks": "x7", "Day": "31/02/2026"},  # two bad values in one row
            {"Code": "", "Marks": "1", "Day": "05/07/2026"},  # empty ID
            {"Code": "S3", "Marks": "2"},  # Day is required and missing
            {"Code": "S4", "Marks": "3", "Day": "05/07/2026"},
        ],
    )
    result = build(conn, dataset, [CODE, MARKS, DAY])

    assert (result.rows_received, result.rows_loaded, result.rows_rejected) == (4, 1, 3)
    assert rejected(conn, result) == [
        (1, "test.csv", 1, "Day", "31/02/2026", "cannot_convert"),
        (2, "test.csv", 1, "Marks", "x7", "cannot_convert"),
        (3, "test.csv", 2, "Code", "", "empty_not_allowed"),
        (4, "test.csv", 3, "Day", None, "empty_not_allowed"),
    ]


def test_the_lowest_row_keeps_a_repeated_id(conn, add_raw_rows):
    dataset = add_raw_rows(
        T,
        [
            ("a.csv", 1, {"Code": "S1"}),  # "a" sorts after "B" in byte order
            ("B.csv", 9, {"Code": "S1"}),
            ("B.csv", 2, {"Code": "S1"}),
            ("B.csv", 3, {"Code": "S2"}),
        ],
    )
    result = build(conn, dataset, [CODE])

    assert [(r["source_file"], r["source_row"]) for r in rows(conn, result)] == [("B.csv", 2), ("B.csv", 3)]
    assert rejected(conn, result) == [
        (1, "B.csv", 9, None, None, "duplicate_id"),
        (2, "a.csv", 1, None, None, "duplicate_id"),
    ]


def test_repeated_ids_compare_typed_values(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "0078"}, {"Code": "78"}, {"Code": "079"}])
    result = build(conn, dataset, [col("Code", "student_id", "integer", pid=True)])
    assert [r["student_id"] for r in rows(conn, result)] == [78, 79]
    assert rejected(conn, result) == [(1, "test.csv", 2, None, None, "duplicate_id")]


def test_a_row_with_a_bad_value_never_counts_as_a_repeat(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1", "Marks": "x"}, {"Code": "S1", "Marks": "1"}])
    result = build(conn, dataset, [CODE, MARKS])
    assert [r["source_row"] for r in rows(conn, result)] == [2]  # row 1 was rejected for its value
    assert [r[5] for r in rejected(conn, result)] == ["cannot_convert"]


def test_without_an_id_nothing_is_a_repeat(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1"}, {"Code": "S1"}])
    result = build(conn, dataset, [col("Code", "student_id")])
    assert (result.rows_loaded, result.rows_rejected) == (2, 0)


def test_a_column_in_no_raw_row_still_builds(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1"}, {"Code": "S2"}])
    result = build(conn, dataset, [CODE, col("Room", "room", empty=True)])
    assert [r["room"] for r in rows(conn, result)] == [None, None]

    required = build(conn, dataset, [CODE, col("Room", "room")])  # required: every row is rejected
    assert (required.rows_loaded, required.rows_rejected) == (0, 2)


@pytest.mark.parametrize(
    "hostile",
    ["marks; DROP TABLE raw_records; --", 'x") ; DELETE FROM builds; --', "Robert'); DROP TABLE x;--", "%(tenant)s"],
)
def test_hostile_source_names_are_only_json_keys(conn, add_raw_rows, hostile):
    dataset = add_raw_rows(T, [{hostile: "7", "Code": "S1"}, {hostile: "x", "Code": "S2"}])
    result = build(conn, dataset, [CODE, col(hostile, "marks", "integer")])
    assert [r["marks"] for r in rows(conn, result)] == [7]
    assert rejected(conn, result) == [(1, "test.csv", 2, hostile, "x", "cannot_convert")]
    assert conn.execute("SELECT count(*) AS n FROM raw_records WHERE dataset = %s", (dataset,)).fetchone()["n"] == 2


# --- rebuilding, versions side by side, and safety ----------------------------------------------


def test_a_rebuild_replaces_the_tables_and_retires_the_old_ones(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": f"S{i}"} for i in range(1, 11)] + [{"Code": "S1"}])
    first = build(conn, dataset, [CODE])
    second = build(conn, dataset, version=1)

    assert (second.rows_received, second.rows_loaded, second.rows_rejected) == (11, 10, 1)
    assert len(rows(conn, second)) == 10  # never duplicated
    assert second.rows_table != first.rows_table
    assert second.retired == (first.rows_table, first.rejected_table)
    pointer = conn.execute(
        "SELECT rows_table, rows_loaded FROM builds WHERE tenant_id = %s AND dataset = %s AND version = 1",
        (T, dataset),
    ).fetchall()
    assert pointer == [{"rows_table": second.rows_table, "rows_loaded": 10}]
    retired = conn.execute(
        "SELECT table_name FROM retired_tables WHERE table_name = ANY(%s) ORDER BY 1",
        ([first.rows_table, first.rejected_table],),
    ).fetchall()
    assert len(retired) == 2
    assert table_exists(conn, first.rows_table)  # dropped later by the janitor, not now


def test_two_versions_sit_side_by_side(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1", "Marks": "7"}, {"Code": "S2", "Marks": "7.5"}])
    v1 = build(conn, dataset, [CODE, col("Marks", "marks", "integer")])
    v2 = build(conn, dataset, [CODE, col("Marks", "marks", "decimal")])

    assert [r["marks"] for r in rows(conn, v1)] == [7]
    assert [str(r["marks"]) for r in rows(conn, v2)] == ["7", "7.5"]
    built = conn.execute(
        "SELECT version FROM builds WHERE tenant_id = %s AND dataset = %s ORDER BY 1", (T, dataset)
    ).fetchall()
    assert [b["version"] for b in built] == [1, 2]


def test_counts_that_do_not_add_up_publish_nothing(conn, add_raw_rows, monkeypatch):
    dataset = add_raw_rows(T, [{"Code": "S1"}, {"Code": "S2"}])
    real = builder._fill_rows_table
    monkeypatch.setattr(builder, "_fill_rows_table", lambda d, t: real(d, t) + sql.SQL(" AND s.source_row = 1"))
    created_before = clean_tables(conn)

    with pytest.raises(BuildCountsDoNotAddUp):
        build(conn, dataset, [CODE])
    assert conn.execute("SELECT count(*) AS n FROM builds WHERE dataset = %s", (dataset,)).fetchone()["n"] == 0
    assert clean_tables(conn) == created_before  # the new tables went with the rollback


def test_building_outside_a_transaction_is_refused(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1"}])
    version = save_version(conn, T, dataset, [CODE])
    with pytest.raises(RuntimeError, match="inside a transaction"):
        build_version(conn, T, dataset, version, Design.from_dicts([CODE]), new_job(conn, T, dataset, version))


def test_table_names_are_checked_before_use():
    for name in ["b_0123456789ab_rows", "b_0123456789ab_rejected"]:
        assert build_table(name).as_string(None) == f'clean."{name}"'
    for name in ["students", "b_0123456789ab_rows; DROP TABLE x", "b_0123456789AB_rows", "b_123_rows"]:
        with pytest.raises(ValueError):
            build_table(name)


# --- the seed -----------------------------------------------------------------------------------


@pytest.mark.slow
def test_green_valley_attendance_builds_fast(seeded_db, conn):
    path = Path(__file__).resolve().parents[2] / "suggestions" / "term_1" / "green_valley_attendance.json"
    columns = json.loads(path.read_text())["columns"]
    started = time.perf_counter()
    result = build(conn, "attendance", columns, tenant="green_valley")
    elapsed = time.perf_counter() - started

    assert (result.rows_received, result.rows_loaded, result.rows_rejected) == (250_000, 249_875, 125)
    assert elapsed < 60, f"took {elapsed:.1f} s"
    reasons = conn.execute(
        sql.SQL('SELECT DISTINCT "column", reason FROM {}').format(build_table(result.rejected_table))
    ).fetchall()
    assert reasons == [{"column": "Date", "reason": "cannot_convert"}]


def test_a_failed_build_leaves_no_temporary_tables(conn, migrated_db, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1"}])
    version = save_version(conn, T, dataset, [CODE])
    with psycopg.connect(migrated_db) as own:
        with pytest.raises(psycopg.errors.ForeignKeyViolation), own.transaction():
            build_version(own, T, dataset, version, Design.from_dicts([CODE]), uuid.uuid4())  # no such job
        assert own.execute("SELECT to_regclass('pg_temp.ss_stage')").fetchone()[0] is None
