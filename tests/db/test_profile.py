"""Profiling raw rows: counts per check, sample rows, recorded failures, and the real seed numbers."""

import json
import time
import uuid
from pathlib import Path

import pytest

from app.db.profile import profile_dataset, record_failures
from app.rules.checks import SampleRow, decide, evaluate
from app.rules.model import Column, Design

ROOT = Path(__file__).resolve().parents[2]
T = "zz_tenant"


def run(conn, dataset: str, design: Design, tenant: str = T):
    with conn.transaction():
        return profile_dataset(conn, tenant, dataset, design)


def column(name, meaning, type_="text", empty=False, pid=False, **extra) -> Column:
    return Column(name, meaning, type_, can_be_empty=empty, part_of_id=pid, **extra)


def test_counts_for_each_kind_of_value(conn, add_raw_rows):
    dataset = add_raw_rows(
        T,
        [
            {"Code": "001", "Marks": "78", "Day": "05/07/2026"},
            {"Code": "002", "Marks": "AB", "Day": "15/07/2026"},
            {"Code": "003", "Marks": "x", "Day": "31/02/2026"},
            {"Code": "004", "Marks": " ", "Day": "06/07/2026"},
            {"Code": "005", "Day": "07/07/2026"},  # Marks missing from the row
        ],
    )
    design = Design(
        (
            column("Code", "student_id", "integer", pid=True),
            column("Marks", "marks", "integer", empty=True, empty_values=("AB",)),
            column("Day", "date", "date", format="DD/MM/YYYY"),
        )
    )
    profile = run(conn, dataset, design)

    code, marks, day = (profile.columns[n] for n in ("Code", "Marks", "Day"))
    assert (code.present, code.rows, code.empty, code.cast_failed, code.leading_zeros) == (True, 5, 0, 0, 5)
    assert (marks.empty, marks.non_empty, marks.cast_failed) == (3, 2, 1)  # AB, blank and missing are empty
    assert marks.samples["type_cast"] == (SampleRow("test.csv", 3),)  # "x"
    assert (day.cast_failed, day.date_checked, day.date_ambiguous) == (1, 4, 3)  # 15/07 cannot be swapped
    assert profile.table.rows == 5


def test_a_column_in_no_raw_row_is_not_present(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "A"}])
    profile = run(conn, dataset, Design((column("Code", "student_id"), column("Room", "room", empty=True))))
    assert profile.columns["Code"].present is True
    assert profile.columns["Room"].present is False
    assert profile.columns["Room"].empty == 1


def test_repeated_and_empty_ids(conn, add_raw_rows):
    dataset = add_raw_rows(
        T,
        [
            {"Roll": "1", "Section": "A"},
            {"Roll": "1", "Section": "B"},  # different full ID
            {"Roll": " 1 ", "Section": "A"},  # repeats row 1 once trimmed
            {"Roll": "", "Section": "A"},  # empty ID: counted by id_not_empty, not id_unique
            {"Roll": "1", "Section": "A"},  # repeats again
        ],
    )
    design = Design((column("Roll", "student_id", pid=True), column("Section", "section", pid=True)))
    table = run(conn, dataset, design).table

    assert (table.rows, table.id_empty_rows, table.id_full_rows, table.id_repeats) == (5, 1, 4, 2)
    assert table.samples["id_unique"] == (SampleRow("test.csv", 3), SampleRow("test.csv", 5))
    assert table.samples["id_not_empty"] == (SampleRow("test.csv", 4),)


def test_lowest_rows_use_byte_order_whatever_the_database_locale(conn, add_raw_rows):
    """'B.csv' sorts before 'a.csv' in byte order (as Python's sorted()), but after it in en_US."""
    dataset = add_raw_rows(T, [("a.csv", 1, {"Code": "X"}), ("B.csv", 2, {"Code": "X"}), ("B.csv", 1, {"Code": "Y"})])
    table = run(conn, dataset, Design((column("Code", "student_id", pid=True),))).table
    # B.csv row 2 holds the first X, so the X in a.csv is the repeat.
    assert table.samples["id_unique"] == (SampleRow("a.csv", 1),)


def test_at_most_ten_sample_rows_lowest_first(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Marks": "bad"} for _ in range(25)])
    profile = run(conn, dataset, Design((column("Marks", "marks", "integer"),)))
    assert profile.columns["Marks"].cast_failed == 25
    assert [s.source_row for s in profile.columns["Marks"].samples["type_cast"]] == list(range(1, 11))


@pytest.mark.parametrize(
    "hostile",
    ["marks; DROP TABLE raw_records", "'); DROP TABLE raw_records; --", '"; DROP TABLE x; --', "$$ x $$", "a\\b"],
)
def test_hostile_column_names_are_only_ever_json_keys(conn, add_raw_rows, hostile):
    dataset = add_raw_rows(T, [{hostile: "7"}, {hostile: "x"}])
    profile = run(conn, dataset, Design((column(hostile, "marks", "integer", empty_values=(hostile,)),)))
    assert profile.columns[hostile].present is True
    assert profile.columns[hostile].cast_failed == 1
    assert conn.execute("SELECT count(*) AS n FROM raw_records WHERE dataset = %s", (dataset,)).fetchone()["n"] == 2


def test_profiling_outside_a_transaction_is_refused(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "A"}])
    with pytest.raises(RuntimeError, match="inside a transaction"):
        profile_dataset(conn, T, dataset, Design((column("Code", "student_id"),)))


def test_every_failing_value_is_recorded_not_only_samples(conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "1", "Marks": "bad"} for _ in range(15)] + [{"Code": "", "Marks": "9"}])
    design = Design((column("Code", "student_id", pid=True), column("Marks", "marks", "integer")))
    suggestion_id = uuid.uuid4()
    conn.execute("INSERT INTO datasets (tenant_id, dataset) VALUES (%s, %s)", (T, dataset))
    conn.execute(
        "INSERT INTO suggestions (id, tenant_id, dataset, submitted, design, decision, result)"
        " VALUES (%s, %s, %s, '{}', '{}', 'needs_review', '{}')",
        (suggestion_id, T, dataset),
    )
    with conn.transaction():
        profile = profile_dataset(conn, T, dataset, design)
        checks = evaluate(design, profile.columns, profile.table)
        recorded = record_failures(conn, suggestion_id, design, checks)

    rows = conn.execute(
        "SELECT check_name, column_name, count(*) AS n, min(value) AS value FROM check_failures"
        " WHERE suggestion_id = %s GROUP BY 1, 2 ORDER BY 1",
        (suggestion_id,),
    ).fetchall()
    assert recorded == 15 + 1 + 1 + 14  # bad marks, the empty Code (not_empty and id_not_empty), repeats
    assert [(r["check_name"], r["column_name"], r["n"]) for r in rows] == [
        ("id_not_empty", None, 1),
        ("id_unique", None, 14),
        ("not_empty", "Code", 1),
        ("type_cast", "Marks", 15),
    ]


# --- the real seed data ------------------------------------------------------------------------


def suggestion(tenant: str, dataset: str) -> Design:
    data = json.loads((ROOT / "suggestions" / "term_1" / f"{tenant}_{dataset}.json").read_text())
    return Design.from_dicts(data["columns"])


def checks_for(conn, tenant: str, dataset: str):
    design = suggestion(tenant, dataset)
    profile = run(conn, dataset, design, tenant=tenant)
    return {(c.check, c.column): c for c in evaluate(design, profile.columns, profile.table)}


@pytest.mark.parametrize(
    "tenant, dataset, decision",
    [
        ("green_valley", "students", "needs_review"),
        ("green_valley", "classes", "approved"),
        ("green_valley", "attendance", "approved"),
        ("green_valley", "exam_marks", "needs_review"),
        ("sunrise", "students", "approved"),
        ("sunrise", "classes", "needs_review"),
        ("sunrise", "attendance", "approved"),
        ("sunrise", "exam_marks", "needs_review"),
    ],
)
def test_every_term_1_suggestion_gets_the_expected_decision(seeded_db, conn, tenant, dataset, decision):
    assert decide(list(checks_for(conn, tenant, dataset).values())) == decision


def test_green_valley_students_numbers(seeded_db, conn):
    checks = checks_for(conn, "green_valley", "students")
    zeros, repeats = checks[("leading_zeros", "Roll_No")], checks[("id_unique", None)]
    assert (zeros.passed, zeros.failed) == (False, 2001)
    assert (repeats.passed, repeats.failed) == (False, 1)
    assert repeats.sample_rows == (SampleRow("gv_students_2026.xlsx", 418),)


def test_green_valley_attendance_and_marks_numbers(seeded_db, conn):
    dates = checks_for(conn, "green_valley", "attendance")[("type_cast", "Date")]
    assert (dates.passed, dates.failed, dates.checked) == (True, 125, 250_000)
    marks = checks_for(conn, "green_valley", "exam_marks")[("type_cast", "Marks")]
    assert (marks.passed, marks.failed, marks.checked, marks.failure_rate) == (False, 160, 20_000, 0.008)


def test_sunrise_exam_marks_numbers(seeded_db, conn):
    checks = checks_for(conn, "sunrise", "exam_marks")
    assert (checks[("date_ambiguous", "Exam_Date")].failed, checks[("date_ambiguous", "Exam_Date")].checked) == (
        8640,
        8640,
    )
    assert checks[("not_empty", "Score")].failed == 95


def test_profiling_250000_rows_is_fast(seeded_db, conn):
    started = time.perf_counter()
    run(conn, "attendance", suggestion("green_valley", "attendance"), tenant="green_valley")
    elapsed = time.perf_counter() - started
    assert elapsed < 5, f"took {elapsed:.2f} s"
