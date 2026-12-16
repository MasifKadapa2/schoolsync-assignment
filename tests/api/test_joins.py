"""POST /joins/check against real clean tables."""

import pytest

from tests.api.conftest import GV, SR, headers
from tests.api.test_approve import approve
from tests.api.test_builds import build
from tests.api.test_suggestions import suggest
from tests.support import TERM1_FIXES, save_version, seed_suggestion


def col(name, meaning, type_="text", empty=True, pid=False) -> dict:
    return {"source_name": name, "meaning": meaning, "type": type_, "can_be_empty": empty, "part_of_id": pid}


def check(client, tenant: str, left: tuple, right: tuple):
    def side(s):
        return {"dataset": s[0], "column": s[1]} | ({"version": s[2]} if len(s) > 2 else {})

    body = {"left": side(left), "right": side(right)}
    return client.post(f"/v1/tenants/{tenant}/joins/check", json=body, headers=headers(tenant))


def built(client, conn, add_raw_rows, rows: list[dict], columns: list[dict], tenant: str = GV) -> str:
    dataset = add_raw_rows(tenant, rows)
    build(client, tenant, dataset, save_version(conn, tenant, dataset, columns))
    return dataset


ID = [col("Id", "student_id")]


def test_a_many_to_one_join_that_always_matches_is_safe(client, conn, add_raw_rows):
    marks = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": "S1"}, {"Id": "S2"}], ID)
    students = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": "S2"}, {"Id": "S3"}], ID)

    response = check(client, GV, (marks, "student_id"), (students, "student_id"))
    assert response.status_code == 200
    assert response.json() == {
        "left_rows": 3,
        "right_rows": 3,
        "left_unique": False,
        "right_unique": True,
        "match_rate": 1.0,
        "kind": "many_to_one",
        "double_counts": False,
        "decision": "safe",
    }


def test_a_repeated_right_value_that_matches_double_counts(client, conn, add_raw_rows):
    marks = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": "S2"}], ID)
    students = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": "S1"}, {"Id": "S2"}], ID)
    body = check(client, GV, (marks, "student_id"), (students, "student_id")).json()
    assert (body["kind"], body["double_counts"], body["match_rate"], body["decision"]) == (
        "one_to_many",
        True,
        1.0,
        "unsafe",
    )


def test_repeats_on_the_right_that_match_nothing_do_not_double_count(client, conn, add_raw_rows):
    marks = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": "S2"}], ID)
    students = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": "S2"}, {"Id": "S9"}, {"Id": "S9"}], ID)
    body = check(client, GV, (marks, "student_id"), (students, "student_id")).json()
    assert (body["right_unique"], body["double_counts"], body["decision"]) == (False, False, "safe")


def test_empty_values_never_match_and_low_match_rates_are_unsafe(client, conn, add_raw_rows):
    left = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": ""}, {"Id": ""}, {"Id": "S7"}], ID)
    right = built(client, conn, add_raw_rows, [{"Id": "S1"}, {"Id": ""}], ID)
    body = check(client, GV, (left, "student_id"), (right, "student_id")).json()
    assert (body["left_rows"], body["match_rate"], body["left_unique"], body["decision"]) == (4, 0.5, True, "unsafe")


def test_values_compare_typed(client, conn, add_raw_rows):
    left = built(client, conn, add_raw_rows, [{"N": "007"}], [col("N", "class_strength", "integer")])
    right = built(client, conn, add_raw_rows, [{"N": "7"}], [col("N", "class_strength", "integer")])
    assert check(client, GV, (left, "class_strength"), (right, "class_strength")).json()["match_rate"] == 1.0


def test_a_left_side_with_no_values_has_a_match_rate_of_0(client, conn, add_raw_rows):
    left = built(client, conn, add_raw_rows, [{"Id": ""}], ID)
    right = built(client, conn, add_raw_rows, [{"Id": "S1"}], ID)
    body = check(client, GV, (left, "student_id"), (right, "student_id")).json()
    assert (body["match_rate"], body["decision"]) == (0.0, "unsafe")


def test_each_side_reads_the_version_asked_for(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Id": "S1", "Code": "S1"}, {"Id": "S2", "Code": "S1"}])
    v1 = save_version(conn, GV, dataset, [col("Id", "student_id")])
    v2 = save_version(conn, GV, dataset, [col("Code", "student_id")])
    build(client, GV, dataset, v1)
    build(client, GV, dataset, v2)
    assert check(client, GV, (dataset, "student_id", v1), (dataset, "student_id", v1)).json()["right_unique"]
    assert not check(client, GV, (dataset, "student_id"), (dataset, "student_id")).json()["right_unique"]  # v2


# --- refusals -----------------------------------------------------------------------------------


def test_a_meaning_missing_from_the_version_is_422(client, conn, add_raw_rows):
    left = built(client, conn, add_raw_rows, [{"Id": "S1"}], ID)
    response = check(client, GV, (left, "student_id"), (left, "house"))
    assert response.status_code == 422
    assert response.json()["type"].endswith("/invalid_join")
    assert "house" in response.json()["detail"]


def test_columns_of_different_types_are_422(client, conn, add_raw_rows):
    left = built(client, conn, add_raw_rows, [{"N": "7"}], [col("N", "class_strength", "integer")])
    right = built(client, conn, add_raw_rows, [{"N": "7"}], [col("N", "class_strength", "decimal")])
    response = check(client, GV, (left, "class_strength"), (right, "class_strength"))
    assert response.status_code == 422
    assert "different types" in response.json()["detail"]


def test_an_unbuilt_side_is_409(client, conn, add_raw_rows):
    left = built(client, conn, add_raw_rows, [{"Id": "S1"}], ID)
    unbuilt = add_raw_rows(GV, [{"Id": "S1"}])
    save_version(conn, GV, unbuilt, ID)
    response = check(client, GV, (left, "student_id"), (unbuilt, "student_id"))
    assert response.status_code == 409
    assert response.json()["type"].endswith("/not_built")


def test_unknown_datasets_versions_and_other_groups_data_are_404(client, conn, add_raw_rows):
    left = built(client, conn, add_raw_rows, [{"Id": "S1"}], ID)
    theirs = built(client, conn, add_raw_rows, [{"Id": "S1"}], ID, tenant=SR)
    assert check(client, GV, (left, "student_id"), ("zz_nothing", "student_id")).status_code == 404
    assert check(client, GV, (left, "student_id"), (left, "student_id", 9)).status_code == 404
    assert check(client, GV, (left, "student_id"), (theirs, "student_id")).status_code == 404


@pytest.mark.parametrize(
    "body",
    [{}, {"left": {"dataset": "a", "column": "student_id"}}, {"left": {"dataset": "a", "column": "nope"},
     "right": {"dataset": "b", "column": "student_id"}}],
)  # fmt: skip
def test_malformed_requests_are_422(client, body):
    assert client.post(f"/v1/tenants/{GV}/joins/check", json=body, headers=headers(GV)).status_code == 422


# --- the seed -----------------------------------------------------------------------------------


def seed_build(client, tenant: str, dataset: str) -> int:
    result = suggest(client, tenant, dataset, seed_suggestion(1, tenant, dataset))
    if result["decision"] == "needs_review":
        result = approve(client, tenant, result["suggestion_id"], TERM1_FIXES[(tenant, dataset)]).json()
    build(client, tenant, dataset, result["version"])
    return result["version"]


@pytest.mark.slow
def test_the_seed_joins(seeded_db, client):
    for tenant in (GV, SR):
        for dataset in ("exam_marks", "students"):
            seed_build(client, tenant, dataset)

    safe = check(client, SR, ("exam_marks", "student_id"), ("students", "student_id")).json()
    assert (safe["left_rows"], safe["right_rows"], safe["kind"], safe["match_rate"], safe["decision"]) == (
        8640,
        720,
        "many_to_one",
        1.0,
        "safe",
    )
    unsafe = check(client, GV, ("exam_marks", "student_id"), ("students", "student_id")).json()
    assert (unsafe["right_unique"], unsafe["double_counts"], unsafe["decision"]) == (False, True, "unsafe")
