"""Hostile names, end to end: source columns and dataset names that try to break SQL never do.

Every source_name below goes through suggest, approve, build, rows, rejected and a join. It is
only ever a JSON key (a bind parameter), so each step works as for a plain name, and every table
is still there, with the same rows, afterwards.
"""

import pytest

from tests.api.conftest import GV, headers
from tests.api.test_approve import approve
from tests.api.test_builds import build
from tests.api.test_joins import check as join
from tests.api.test_reads import read_all
from tests.api.test_suggestions import suggest

HOSTILE = [
    "marks; DROP TABLE raw_records",
    '"; DROP TABLE raw_records; --',
    "Robert'); DROP TABLE students;--",
    "$$; DROP TABLE raw_records; $$",
    "a\\b",
    "Score\nNext",
    "😀",
    "x" * 200,
    "%(tenant)s",
    "{0}",
    "Marks",  # differs from "marks " below only by case and a trailing space
    "marks ",
]
CODE = {"source_name": "Code", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True}
TABLES = ["raw_records", "datasets", "suggestions", "check_failures", "dataset_versions", "build_jobs", "builds"]


def counts(conn) -> dict[str, int]:
    from psycopg import sql

    return {
        t: conn.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(t))).fetchone()["n"]
        for t in TABLES
    }


@pytest.mark.parametrize("name", HOSTILE, ids=range(len(HOSTILE)))
def test_a_hostile_source_name_goes_all_the_way_through(client, conn, add_raw_rows, name):
    rows = [{"Code": f"S{i}", name: str(i)} for i in range(1, 2001)]
    rows[2][name] = "x"  # one value that cannot convert (0.05%: the type check still passes)
    rows[4][name] = ""  # one empty value, though the suggestion says it cannot be empty
    dataset = add_raw_rows(GV, rows)
    marks = {"source_name": name, "meaning": "marks", "type": "integer", "can_be_empty": False, "part_of_id": False}

    result = suggest(client, GV, dataset, [CODE, marks])
    assert result["decision"] == "needs_review"
    failing = [(c["check"], c["column"]) for c in result["checks"] if not c["passed"]]
    assert failing == [("not_empty", name)]

    response = approve(client, GV, result["suggestion_id"], [{"source_name": name, "can_be_empty": True}])
    assert response.status_code == 200, response.text
    version = response.json()["version"]
    saved = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions/{version}", headers=headers(GV)).json()
    assert [c["source_name"] for c in saved["columns"]] == ["Code", name]

    before = counts(conn)
    job = build(client, GV, dataset, version)
    assert (job["status"], job["rows_loaded"], job["rows_rejected"]) == ("succeeded", 1999, 1)
    loaded = read_all(client, GV, dataset, version=version, limit=1000)
    assert loaded[0]["marks"] == 1 and len(loaded) == 1999
    assert read_all(client, GV, dataset, "rejected", version=version) == [
        {"source_file": "test.csv", "source_row": 3, "column": name, "value": "x", "reason": "cannot_convert"}
    ]
    assert join(client, GV, (dataset, "marks"), (dataset, "marks")).json()["decision"] == "safe"

    after = counts(conn)
    assert after["raw_records"] == before["raw_records"]  # nothing dropped or deleted
    assert all(after[t] >= before[t] for t in TABLES)


def test_names_that_differ_only_by_case_or_spaces_stay_apart(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Score": "1", "score": "2", "Score ": "3"}])
    columns = [
        CODE,
        {"source_name": "Score", "meaning": "marks", "type": "integer", "can_be_empty": False, "part_of_id": False},
        {"source_name": "score", "meaning": "max_marks", "type": "integer", "can_be_empty": False, "part_of_id": False},
        {"source_name": "Score ", "meaning": "class_strength", "type": "integer", "can_be_empty": False,
         "part_of_id": False},
    ]  # fmt: skip
    result = suggest(client, GV, dataset, columns)
    assert result["decision"] == "approved"
    build(client, GV, dataset, result["version"])
    row = read_all(client, GV, dataset, version=result["version"])[0]
    assert (row["marks"], row["max_marks"], row["class_strength"]) == (1, 2, 3)


@pytest.mark.parametrize(
    "dataset",
    ["x;drop", "x'; DELETE FROM suggestions; --", "%00", "a%00b", "x" * 500, "Students", "students%20", "%E2%80%8B"],
)
@pytest.mark.parametrize("path", ["versions", "versions/1", "rows", "rejected?version=1"])
def test_odd_dataset_names_in_paths_are_404(client, dataset, path):
    response = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/{path}", headers=headers(GV))
    assert response.status_code == 404, response.text
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.parametrize("dataset", ["x;drop", "%00", "x" * 500])
def test_odd_dataset_names_when_building_are_404(client, dataset):
    url = f"/v1/tenants/{GV}/datasets/{dataset}/builds"
    assert client.post(url, json={"version": 1}, headers=headers(GV)).status_code == 404


@pytest.mark.parametrize("dataset", ["x;drop", "a\u0000b", "x" * 500, ""])
def test_odd_dataset_names_in_a_join_are_refused_cleanly(client, dataset):
    side = {"dataset": dataset, "column": "student_id"}
    response = client.post(f"/v1/tenants/{GV}/joins/check", json={"left": side, "right": side}, headers=headers(GV))
    assert response.status_code in (404, 422), response.text


@pytest.mark.parametrize("dataset", ["x;drop", "Students", "a\u0000b", "x" * 64, "_x", "1x"])
def test_odd_dataset_names_in_a_suggestion_are_422(client, dataset):
    body = {"dataset": dataset, "columns": [CODE]}
    response = client.post(f"/v1/tenants/{GV}/suggestions", json=body, headers=headers(GV))
    assert response.status_code == 422


def test_the_key_is_checked_before_the_dataset_name(client):
    assert client.get(f"/v1/tenants/{GV}/datasets/x;drop/rows").status_code == 401
