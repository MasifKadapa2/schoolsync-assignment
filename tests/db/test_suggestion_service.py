"""The suggestion service with the database: requests at the same time, and term 2 changes."""

import threading

import psycopg
import pytest
from psycopg.rows import dict_row

from app.errors import Problem
from tests.conftest import TERM2_PREFIX
from tests.support import approve_with as approve
from tests.support import seed_suggestion
from tests.support import suggest_with as suggest

T = "zz_tenant"
COLUMNS = [
    {"source_name": "Code", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True},
    {"source_name": "Marks", "meaning": "marks", "type": "integer", "can_be_empty": False, "part_of_id": False},
]


def test_two_requests_saving_the_same_new_design_make_one_version(migrated_db, conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": f"S{i}", "Marks": str(i)} for i in range(1, 2001)])
    start = threading.Barrier(2)
    results: list[dict] = []
    errors: list[BaseException] = []

    def request() -> None:
        try:
            with psycopg.connect(migrated_db, row_factory=dict_row) as own:
                start.wait()
                results.append(suggest(own, T, dataset, COLUMNS))
        except BaseException as exc:  # reported below, not lost in the thread
            errors.append(exc)

    threads = [threading.Thread(target=request) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not errors, errors
    # One saved version 1; the other waited for the dataset lock, then found it identical.
    assert sorted((r["version"], str(r["change_type"])) for r in results) == [(1, "None"), (1, "first_version")]
    saved = conn.execute(
        "SELECT count(*) AS n FROM dataset_versions WHERE tenant_id = %s AND dataset = %s", (T, dataset)
    ).fetchone()
    assert saved["n"] == 1


def test_two_approvals_of_one_suggestion_take_turns(migrated_db, conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": f"S{i}", "Marks": "x" if i <= 10 else str(i)} for i in range(1, 2001)])
    suggestion_id = suggest(conn, T, dataset, COLUMNS)["suggestion_id"]
    start = threading.Barrier(2)
    outcomes: list[str] = []

    def request() -> None:
        with psycopg.connect(migrated_db, row_factory=dict_row) as own:
            start.wait()
            try:
                outcomes.append(approve(own, T, suggestion_id, [{"source_name": "Marks", "type": "text"}])["decision"])
            except Problem as problem:
                outcomes.append(problem.code)

    threads = [threading.Thread(target=request) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(outcomes) == ["already_approved", "approved"]


def test_a_failed_request_saves_nothing(conn, add_raw_rows, monkeypatch):
    dataset = add_raw_rows(T, [{"Code": "S1", "Marks": "x"}])

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("app.services.suggestions.record_failures", broken)
    with pytest.raises(RuntimeError):
        suggest(conn, T, dataset, COLUMNS)
    saved = conn.execute("SELECT count(*) AS n FROM suggestions WHERE dataset = %s", (dataset,)).fetchone()
    assert saved["n"] == 0


# --- term 2 (rows loaded under the t2_ school groups) -----------------------------------------

GV2, SR2 = TERM2_PREFIX + "green_valley", TERM2_PREFIX + "sunrise"


def saved_change_type(conn, tenant: str, dataset: str, version: int) -> str:
    """The change type stored with a version. Asked rather than taken from the response, because
    another test may have saved the same term 2 design first (then the response's is null)."""
    return conn.execute(
        "SELECT change_type FROM dataset_versions WHERE tenant_id = %s AND dataset = %s AND version = %s",
        (tenant, dataset, version),
    ).fetchone()["change_type"]


def test_term_2_green_valley_marks_widen_to_decimal(term2_versions, conn):
    v1 = term2_versions[("green_valley", "exam_marks")]
    result = suggest(conn, GV2, "exam_marks", seed_suggestion(2, "green_valley", "exam_marks"))
    assert (result["decision"], result["version"]) == ("approved", v1 + 1)
    assert saved_change_type(conn, GV2, "exam_marks", result["version"]) == "type_widened"


def test_term_2_green_valley_students_add_house(term2_versions, conn):
    v1 = term2_versions[("green_valley", "students")]
    result = suggest(conn, GV2, "students", seed_suggestion(2, "green_valley", "students"))
    assert (result["decision"], result["version"]) == ("approved", v1 + 1)
    assert saved_change_type(conn, GV2, "students", result["version"]) == "column_added"


def test_term_2_sunrise_students_drops_a_column_that_could_not_be_empty(term2_versions, conn):
    v1 = term2_versions[("sunrise", "students")]
    result = suggest(conn, SR2, "students", seed_suggestion(2, "sunrise", "students"))
    assert (result["decision"], result["change_type"], result["version"]) == ("needs_review", "column_removed", None)

    approved = approve(conn, SR2, result["suggestion_id"])  # a person agrees DOB is gone
    assert (approved["decision"], approved["change_type"]) == ("approved", "column_removed")
    assert approved["version"] == v1 + 1


def test_term_2_sunrise_attendance_changes_the_id(term2_versions, conn):
    result = suggest(conn, SR2, "attendance", seed_suggestion(2, "sunrise", "attendance"))
    assert (result["decision"], result["change_type"]) == ("needs_review", "other")
    repeats = next(c for c in result["checks"] if c["check"] == "id_unique")
    assert repeats["passed"] is False  # Admission No alone repeats on every school day

    with pytest.raises(Problem) as refused:  # a person cannot accept an ID that repeats
        approve(conn, SR2, result["suggestion_id"])
    assert refused.value.code == "checks_failed"
    fixed = approve(conn, SR2, result["suggestion_id"], [{"source_name": "Att_Date", "part_of_id": True}])
    assert fixed["decision"] == "approved"
