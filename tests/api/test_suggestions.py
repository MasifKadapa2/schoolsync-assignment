"""POST /suggestions and GET /suggestions/{id}, through HTTP."""

import json
import uuid
from pathlib import Path

import pytest

from tests.api.conftest import GV, SR, headers

ROOT = Path(__file__).resolve().parents[2]
PROBLEM = "application/problem+json"


def col(name, meaning, type_="text", empty=False, pid=False, **extra) -> dict:
    return {"source_name": name, "meaning": meaning, "type": type_, "can_be_empty": empty, "part_of_id": pid} | extra


def post(client, tenant: str, dataset: str, columns: list[dict], **body):
    body = {"dataset": dataset, "columns": columns, **body}
    return client.post(f"/v1/tenants/{tenant}/suggestions", json=body, headers=headers(tenant))


def suggest(client, tenant: str, dataset: str, columns: list[dict]) -> dict:
    response = post(client, tenant, dataset, columns)
    assert response.status_code == 201, response.text
    return response.json()


def versions(client, tenant: str, dataset: str) -> list[tuple[int, str]]:
    body = client.get(f"/v1/tenants/{tenant}/datasets/{dataset}/versions", headers=headers(tenant)).json()
    return [(v["version"], v["change_type"]) for v in body["versions"]]


def check(result: dict, name: str, column: str | None = None) -> dict:
    return next(c for c in result["checks"] if c["check"] == name and c["column"] == column)


ROWS = [{"Code": f"S{i}", "Marks": str(i), "House": "Red"} for i in range(1, 21)]
CODE, MARKS, HOUSE = col("Code", "student_id", pid=True), col("Marks", "marks", "integer"), col("House", "house")


# --- decisions and versions -----------------------------------------------------------------


def test_a_clean_first_suggestion_is_approved_as_version_1(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    result = suggest(client, GV, dataset, [CODE, MARKS])

    assert (result["dataset"], result["decision"], result["version"], result["change_type"]) == (
        dataset,
        "approved",
        1,
        "first_version",
    )
    assert uuid.UUID(result["suggestion_id"])
    assert [(c["check"], c["column"]) for c in result["checks"]] == [
        ("column_exists", "Code"),
        ("not_empty", "Code"),
        ("column_exists", "Marks"),
        ("type_cast", "Marks"),
        ("leading_zeros", "Marks"),
        ("not_empty", "Marks"),
        ("id_present", None),
        ("id_not_empty", None),
        ("id_unique", None),
    ]
    assert versions(client, GV, dataset) == [(1, "first_version")]


def test_change_types_follow_the_latest_version(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    steps = [
        ([CODE, MARKS], "first_version", 1),
        ([CODE, MARKS, HOUSE], "column_added", 2),
        ([CODE, MARKS | {"type": "decimal"}, HOUSE], "type_widened", 3),
        ([HOUSE, MARKS | {"type": "decimal"}, CODE], None, 3),  # the same columns reordered: identical
    ]
    for columns, change_type, version in steps:
        result = suggest(client, GV, dataset, columns)
        assert (result["decision"], result["change_type"], result["version"]) == ("approved", change_type, version)
    assert versions(client, GV, dataset) == [(1, "first_version"), (2, "column_added"), (3, "type_widened")]


def test_the_same_design_twice_makes_one_version(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    first = suggest(client, GV, dataset, [CODE | {"confidence": 0.9}, MARKS])
    again = suggest(client, GV, dataset, [MARKS, CODE | {"confidence": 0.4}])  # order and confidence never count
    assert first["version"] == again["version"] == 1
    assert again["change_type"] is None
    assert first["suggestion_id"] != again["suggestion_id"]
    assert versions(client, GV, dataset) == [(1, "first_version")]


def test_a_change_that_needs_a_person_saves_no_version(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    suggest(client, GV, dataset, [CODE, MARKS])
    result = suggest(client, GV, dataset, [CODE])  # removes Marks, which could not be empty

    assert (result["decision"], result["change_type"], result["version"]) == ("needs_review", "column_removed", None)
    assert all(c["passed"] for c in result["checks"])
    assert versions(client, GV, dataset) == [(1, "first_version")]


def test_a_column_in_no_raw_row_is_rejected(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    result = suggest(client, GV, dataset, [CODE, col("Room", "room")])

    assert (result["decision"], result["version"]) == ("rejected", None)
    assert check(result, "column_exists", "Room")["passed"] is False
    assert versions(client, GV, dataset) == []


def test_failing_checks_need_review_and_every_failing_value_is_kept(client, conn, add_raw_rows):
    rows = [{"Code": f"S{i}", "Marks": "AB" if i % 2 else str(i)} for i in range(1, 25)]
    dataset = add_raw_rows(GV, rows)
    result = suggest(client, GV, dataset, [CODE, MARKS])

    cast = check(result, "type_cast", "Marks")
    assert (result["decision"], cast["passed"], cast["failed"], cast["checked"]) == ("needs_review", False, 12, 24)
    assert len(cast["sample_rows"]) == 10
    assert cast["sample_rows"][0] == {"source_file": "test.csv", "source_row": 1}
    saved = conn.execute(
        "SELECT check_name, column_name, count(*) AS n, min(value) AS value FROM check_failures"
        " WHERE suggestion_id = %s GROUP BY 1, 2",
        (result["suggestion_id"],),
    ).fetchall()
    assert saved == [{"check_name": "type_cast", "column_name": "Marks", "n": 12, "value": "AB"}]


@pytest.mark.parametrize(
    "tenant, dataset, decision",
    [
        (GV, "students", "needs_review"),
        (GV, "classes", "approved"),
        (GV, "attendance", "approved"),
        (GV, "exam_marks", "needs_review"),
        (SR, "students", "approved"),
        (SR, "classes", "needs_review"),
        (SR, "attendance", "approved"),
        (SR, "exam_marks", "needs_review"),
    ],
)
def test_every_term_1_seed_suggestion(seeded_db, client, tenant, dataset, decision):
    body = json.loads((ROOT / "suggestions" / "term_1" / f"{tenant}_{dataset}.json").read_text())
    result = suggest(client, tenant, dataset, body["columns"])
    assert result["decision"] == decision
    assert (result["version"] is not None) == (decision == "approved")


# --- refused requests -----------------------------------------------------------------------


def test_a_dataset_without_raw_rows_is_404(client):
    response = post(client, GV, "zz_no_such_dataset", [CODE])
    assert response.status_code == 404
    assert response.headers["content-type"].startswith(PROBLEM)


def test_another_groups_dataset_is_404(client, add_raw_rows):
    dataset = add_raw_rows(SR, ROWS)
    assert post(client, GV, dataset, [CODE]).status_code == 404


def test_a_tenant_id_for_another_group_is_422(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    response = post(client, GV, dataset, [CODE], tenant_id=SR)
    assert response.status_code == 422
    assert response.json()["type"].endswith("/invalid_suggestion")
    assert post(client, GV, dataset, [CODE], tenant_id=GV).status_code == 201


def test_an_unknown_type_is_422(client):
    response = post(client, GV, "students", [col("Roll_No", "student_id", "number")])
    assert response.status_code == 422
    assert response.json()["type"].endswith("/invalid_suggestion")


# --- reading a suggestion -------------------------------------------------------------------


def test_a_suggestion_reads_back_as_it_was_answered(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    result = suggest(client, GV, dataset, [CODE, MARKS])
    response = client.get(f"/v1/tenants/{GV}/suggestions/{result['suggestion_id']}", headers=headers(GV))
    assert response.status_code == 200
    assert response.json() == result


@pytest.mark.parametrize("suggestion_id", ["not-a-uuid", str(uuid.uuid4()), "1; DROP TABLE suggestions"])
def test_an_unknown_suggestion_is_404(client, suggestion_id):
    response = client.get(f"/v1/tenants/{GV}/suggestions/{suggestion_id}", headers=headers(GV))
    assert response.status_code == 404


def test_another_groups_suggestion_is_404(client, add_raw_rows):
    dataset = add_raw_rows(SR, ROWS)
    result = suggest(client, SR, dataset, [CODE])
    response = client.get(f"/v1/tenants/{GV}/suggestions/{result['suggestion_id']}", headers=headers(GV))
    assert response.status_code == 404


def test_a_suggestion_is_committed_before_its_response_is_sent():
    """The request's transaction ends with the route function, not after the response (FastAPI's
    default for yield dependencies). Otherwise approving straight after a 201 can get a 404."""
    from typing import get_args

    from app.api.deps import ConnDep

    assert get_args(ConnDep)[1].scope == "function"
