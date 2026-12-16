"""POST /suggestions/{id}/approve, through HTTP."""

import uuid

import pytest

from tests.api.conftest import GV, SR, headers
from tests.api.test_suggestions import CODE, MARKS, ROWS, check, col, suggest, versions
from tests.support import TERM1_FIXES, seed_suggestion

PROBLEM = "application/problem+json"


def approve(client, tenant: str, suggestion_id: str, columns: list[dict] | None = None, **body):
    body = {"approved_by": "head.teacher", **body} | ({"columns": columns} if columns is not None else {})
    return client.post(f"/v1/tenants/{tenant}/suggestions/{suggestion_id}/approve", json=body, headers=headers(tenant))


def failures(conn, suggestion_id: str) -> list[tuple]:
    rows = conn.execute(
        "SELECT check_name, column_name, source_row, value FROM check_failures WHERE suggestion_id = %s"
        " ORDER BY 1, 2, 3",
        (suggestion_id,),
    ).fetchall()
    return [tuple(r.values()) for r in rows]


def needs_review(client, add_raw_rows) -> tuple[str, dict]:
    """A fresh dataset whose suggestion fails a data check: Marks has a value that is not a number."""
    dataset = add_raw_rows(GV, [*ROWS, {"Code": "S99", "Marks": "absent"}])
    result = suggest(client, GV, dataset, [CODE, MARKS])
    assert result["decision"] == "needs_review"
    return dataset, result


# --- approving -------------------------------------------------------------------------------


def test_approving_with_a_fix_saves_a_version(client, conn, add_raw_rows):
    dataset, result = needs_review(client, add_raw_rows)
    response = approve(client, GV, result["suggestion_id"], [{"source_name": "Marks", "type": "text"}])

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["suggestion_id"], body["decision"], body["version"], body["change_type"]) == (
        result["suggestion_id"],
        "approved",
        1,
        "first_version",
    )
    assert versions(client, GV, dataset) == [(1, "first_version")]
    saved = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions/1", headers=headers(GV)).json()
    assert [(c["source_name"], c["type"]) for c in saved["columns"]] == [("Code", "text"), ("Marks", "text")]
    assert client.get(f"/v1/tenants/{GV}/suggestions/{result['suggestion_id']}", headers=headers(GV)).json() == body
    row = conn.execute("SELECT approved_by FROM suggestions WHERE id = %s", (result["suggestion_id"],)).fetchone()
    assert row["approved_by"] == "head.teacher"
    assert failures(conn, result["suggestion_id"]) == []  # the re-run's failures replace the old ones


def test_judgement_checks_are_accepted_but_still_reported(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": f"S{i}", "Marks": f"0{i}"} for i in range(1, 10)])
    result = suggest(client, GV, dataset, [CODE, MARKS])
    assert result["decision"] == "needs_review"

    body = approve(client, GV, result["suggestion_id"]).json()
    assert (body["decision"], body["version"]) == ("approved", 1)
    assert check(body, "leading_zeros", "Marks")["passed"] is False
    assert len(failures(conn, result["suggestion_id"])) == 9


def test_a_change_that_needs_a_person_is_accepted(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    suggest(client, GV, dataset, [CODE, MARKS])
    result = suggest(client, GV, dataset, [CODE])  # removes Marks, which could not be empty
    body = approve(client, GV, result["suggestion_id"]).json()
    assert (body["decision"], body["version"], body["change_type"]) == ("approved", 2, "column_removed")


def test_a_fix_that_matches_the_latest_version_reuses_it(client, add_raw_rows):
    dataset = add_raw_rows(GV, [*ROWS, {"Code": "S99", "Marks": "absent"}])
    first = approve(client, GV, suggest(client, GV, dataset, [CODE, MARKS])["suggestion_id"], [
        {"source_name": "Marks", "type": "text"}
    ]).json()  # fmt: skip
    again = suggest(client, GV, dataset, [CODE, MARKS])
    body = approve(client, GV, again["suggestion_id"], [{"source_name": "Marks", "type": "text"}]).json()
    assert (body["version"], body["change_type"]) == (first["version"], None)
    assert versions(client, GV, dataset) == [(1, "first_version")]


# --- refusing --------------------------------------------------------------------------------


def test_failing_data_checks_are_409_and_nothing_is_saved(client, conn, add_raw_rows):
    dataset, result = needs_review(client, add_raw_rows)
    before = failures(conn, result["suggestion_id"])

    response = approve(client, GV, result["suggestion_id"], [{"source_name": "Code", "type": "integer"}])
    assert response.status_code == 409
    assert response.headers["content-type"].startswith(PROBLEM)
    problem = response.json()
    assert problem["type"].endswith("/checks_failed")
    assert "type_cast (Code)" in problem["detail"] and "type_cast (Marks)" in problem["detail"]
    assert problem["result"]["decision"] == "needs_review" and problem["result"]["version"] is None
    assert check(problem["result"], "type_cast", "Code")["passed"] is False

    # Nothing changed: the suggestion, its failing values and the versions.
    assert client.get(f"/v1/tenants/{GV}/suggestions/{result['suggestion_id']}", headers=headers(GV)).json() == result
    assert failures(conn, result["suggestion_id"]) == before
    assert versions(client, GV, dataset) == []


def test_approving_twice_is_409(client, add_raw_rows):
    _, result = needs_review(client, add_raw_rows)
    fix = [{"source_name": "Marks", "type": "text"}]
    assert approve(client, GV, result["suggestion_id"], fix).status_code == 200
    again = approve(client, GV, result["suggestion_id"], fix)
    assert again.status_code == 409
    assert again.json()["type"].endswith("/already_approved")


def test_an_approved_suggestion_cannot_be_approved(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    result = suggest(client, GV, dataset, [CODE, MARKS])
    assert approve(client, GV, result["suggestion_id"]).json()["type"].endswith("/already_approved")


def test_a_rejected_suggestion_cannot_be_approved(client, add_raw_rows):
    dataset = add_raw_rows(GV, ROWS)
    result = suggest(client, GV, dataset, [CODE, col("Room", "room")])
    assert result["decision"] == "rejected"
    response = approve(client, GV, result["suggestion_id"], [{"source_name": "Room", "can_be_empty": True}])
    assert response.status_code == 409
    assert response.json()["type"].endswith("/not_reviewable")


@pytest.mark.parametrize(
    "columns, message",
    [
        ([{"source_name": "Nope", "type": "text"}], "No column 'Nope'"),
        ([{"source_name": "Marks", "type": "text"}, {"source_name": "Marks", "type": "text"}], "changed twice"),
        ([{"source_name": "Marks", "type": "date"}], "is a date but has no format"),
        ([{"source_name": "Marks", "meaning": "student_id"}], "used by more than one column"),
        ([{"source_name": "Marks", "can_be_empty": "yes"}], "valid boolean"),
        ([{"source_name": "Marks", "type": "number"}], "Input should be"),
        ([{"type": "text"}], "source_name"),
    ],
)
def test_an_invalid_approval_is_422(client, add_raw_rows, columns, message):
    _, result = needs_review(client, add_raw_rows)
    response = approve(client, GV, result["suggestion_id"], columns)
    assert response.status_code == 422
    assert response.json()["type"].endswith("/invalid_approval")
    assert message in response.json()["detail"]


@pytest.mark.parametrize("suggestion_id", ["not-a-uuid", str(uuid.uuid4())])
def test_an_unknown_suggestion_is_404(client, suggestion_id):
    assert approve(client, GV, suggestion_id).status_code == 404


def test_another_groups_suggestion_is_404(client, add_raw_rows):
    dataset = add_raw_rows(SR, [*ROWS, {"Code": "S99", "Marks": "absent"}])
    result = suggest(client, SR, dataset, [CODE, MARKS])
    assert approve(client, GV, result["suggestion_id"]).status_code == 404
    assert approve(client, SR, result["suggestion_id"], [{"source_name": "Marks", "type": "text"}]).status_code == 200


# --- the term 1 seed --------------------------------------------------------------------------


def test_gv_students_fixing_only_the_type_is_still_409(seeded_db, client):
    result = suggest(client, GV, "students", seed_suggestion(1, GV, "students"))
    response = approve(client, GV, result["suggestion_id"], [{"source_name": "Roll_No", "type": "text"}])
    assert response.status_code == 409
    assert check(response.json()["result"], "id_unique")["passed"] is False  # Roll_No alone repeats


@pytest.mark.parametrize("tenant, dataset", sorted(TERM1_FIXES))
def test_each_term_1_fix_saves_a_version(seeded_db, client, tenant, dataset):
    result = suggest(client, tenant, dataset, seed_suggestion(1, tenant, dataset))
    assert result["decision"] == "needs_review"
    response = approve(client, tenant, result["suggestion_id"], TERM1_FIXES[(tenant, dataset)])
    assert response.status_code == 200, response.text
    assert response.json()["version"] is not None
