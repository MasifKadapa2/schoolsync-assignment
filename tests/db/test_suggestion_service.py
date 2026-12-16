"""The suggestion service with the database: requests at the same time, and term 2 changes."""

import json
import threading
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from app.api.schemas import SuggestionIn
from app.db.repo import TenantRepo
from app.services.suggestions import create_suggestion
from tests.conftest import TERM2_PREFIX

ROOT = Path(__file__).resolve().parents[2]
T = "zz_tenant"


def suggest(conn, tenant: str, dataset: str, columns: list[dict]) -> dict:
    body = SuggestionIn.model_validate({"dataset": dataset, "columns": columns})
    with conn.transaction():
        return create_suggestion(
            TenantRepo(conn, tenant), body.model_dump(mode="json", exclude_unset=True), body.to_design()
        )


def seed_columns(term: int, tenant: str, dataset: str) -> list[dict]:
    return json.loads((ROOT / "suggestions" / f"term_{term}" / f"{tenant}_{dataset}.json").read_text())["columns"]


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

SR2 = TERM2_PREFIX + "sunrise"


def test_term_2_sunrise_students_drops_a_column_that_could_not_be_empty(term2_db, conn):
    assert suggest(conn, SR2, "students", seed_columns(1, "sunrise", "students"))["decision"] == "approved"
    result = suggest(conn, SR2, "students", seed_columns(2, "sunrise", "students"))
    assert (result["decision"], result["change_type"], result["version"]) == ("needs_review", "column_removed", None)


def test_term_2_sunrise_attendance_changes_the_id(term2_db, conn):
    assert suggest(conn, SR2, "attendance", seed_columns(1, "sunrise", "attendance"))["decision"] == "approved"
    result = suggest(conn, SR2, "attendance", seed_columns(2, "sunrise", "attendance"))
    assert (result["decision"], result["change_type"]) == ("needs_review", "other")
    repeats = next(c for c in result["checks"] if c["check"] == "id_unique")
    assert repeats["passed"] is False  # Admission No alone repeats on every school day
