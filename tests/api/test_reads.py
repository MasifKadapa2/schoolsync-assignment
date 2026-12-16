"""GET /datasets/{dataset}/rows and /rejected: typed JSON, ordering, cursors and errors."""

import pytest

from tests.api.conftest import GV, SR, headers
from tests.api.test_builds import build
from tests.support import save_version


def col(name, meaning, type_="text", empty=True, pid=False, **extra) -> dict:
    return {"source_name": name, "meaning": meaning, "type": type_, "can_be_empty": empty, "part_of_id": pid} | extra


def get(client, tenant: str, dataset: str, kind: str = "rows", **params):
    params = {k: v for k, v in params.items() if v is not None}
    return client.get(f"/v1/tenants/{tenant}/datasets/{dataset}/{kind}", params=params, headers=headers(tenant))


def read_all(client, tenant: str, dataset: str, kind: str = "rows", **params) -> list[dict]:
    out, cursor = [], None
    while True:
        body = get(client, tenant, dataset, kind, cursor=cursor, **params).json()
        out += body["rows" if kind == "rows" else "items"]
        cursor = body["next_cursor"]
        if cursor is None:
            return out


TYPED = [
    col("Code", "student_id", empty=False, pid=True),
    col("Marks", "marks", "integer", empty_values=["AB"]),
    col("Max", "max_marks", "decimal"),
    col("Present", "attendance_status", "boolean"),
    col("Day", "date", "date", format="DD-Mon-YYYY"),
]


def test_rows_are_typed_json_in_column_order(client, conn, add_raw_rows):
    dataset = add_raw_rows(
        GV,
        [
            {"Code": " S1 ", "Marks": "078", "Max": "99.50", "Present": "Y", "Day": "05-Jul-2026"},
            {"Code": "S2", "Marks": "AB", "Max": "", "Present": "no"},
        ],
    )
    version = save_version(conn, GV, dataset, TYPED)
    build(client, GV, dataset, version)

    response = get(client, GV, dataset, version=version)
    assert response.status_code == 200
    body = response.json()
    assert (body["dataset"], body["version"], body["next_cursor"]) == (dataset, version, None)
    assert body["rows"] == [
        {
            "source_file": "test.csv",
            "source_row": 1,
            "student_id": "S1",
            "marks": 78,
            "max_marks": 99.5,
            "attendance_status": True,
            "date": "2026-07-05",
        },
        {
            "source_file": "test.csv",
            "source_row": 2,
            "student_id": "S2",
            "marks": None,
            "max_marks": None,
            "attendance_status": False,
            "date": None,
        },
    ]
    assert list(body["rows"][0]) == ["source_file", "source_row", "student_id", "marks", "max_marks",
                                     "attendance_status", "date"]  # fmt: skip


def test_pages_follow_source_file_then_source_row(client, conn, add_raw_rows):
    rows = [("b.csv", n, {"Code": f"B{n}"}) for n in (3, 1, 2)] + [("A.csv", n, {"Code": f"A{n}"}) for n in (2, 1)]
    dataset = add_raw_rows(GV, rows)
    version = save_version(conn, GV, dataset, [col("Code", "student_id")])
    build(client, GV, dataset, version)

    first = get(client, GV, dataset, version=version, limit=2).json()
    assert [r["student_id"] for r in first["rows"]] == ["A1", "A2"]
    assert first["next_cursor"]
    everything = read_all(client, GV, dataset, version=version, limit=2)
    assert [r["student_id"] for r in everything] == ["A1", "A2", "B1", "B2", "B3"]


def test_without_a_version_the_highest_built_one_is_read(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Marks": "7"}])
    v1 = save_version(conn, GV, dataset, [col("Code", "student_id")])
    v2 = save_version(conn, GV, dataset, [col("Code", "student_id"), col("Marks", "marks", "integer")])
    v3 = save_version(conn, GV, dataset, [col("Marks", "marks", "integer")])
    build(client, GV, dataset, v1)
    build(client, GV, dataset, v2)  # v3 is never built

    body = get(client, GV, dataset).json()
    assert (body["version"], body["rows"][0]["marks"]) == (v2, 7)
    assert get(client, GV, dataset, version=v3).status_code == 409


def test_a_cursor_keeps_its_version(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": f"S{i}", "Marks": str(i)} for i in range(1, 6)])
    v1 = save_version(conn, GV, dataset, [col("Code", "student_id")])
    build(client, GV, dataset, v1)
    first = get(client, GV, dataset, limit=2).json()
    assert first["version"] == v1

    v2 = save_version(conn, GV, dataset, [col("Code", "student_id"), col("Marks", "marks", "integer")])
    build(client, GV, dataset, v2)  # now the default, but the listing continues on v1
    rest = get(client, GV, dataset, limit=10, cursor=first["next_cursor"]).json()
    assert rest["version"] == v1
    assert [r["student_id"] for r in rest["rows"]] == ["S3", "S4", "S5"]
    assert "marks" not in rest["rows"][0]

    mismatch = get(client, GV, dataset, version=v2, cursor=first["next_cursor"])
    assert mismatch.status_code == 422
    assert mismatch.json()["type"].endswith("/invalid_cursor")


def test_rejected_values_are_listed_in_order(client, conn, add_raw_rows):
    dataset = add_raw_rows(
        GV,
        [
            ("b.csv", 1, {"Code": "S1", "Marks": "x", "Max": "y"}),
            ("a.csv", 2, {"Code": "S2", "Marks": "1"}),
            ("a.csv", 1, {"Code": "S2", "Marks": "2"}),
            ("a.csv", 3, {"Code": "", "Marks": "3"}),
        ],
    )
    columns = [col("Code", "student_id", empty=False, pid=True), col("Marks", "marks", "integer"),
               col("Max", "max_marks", "decimal")]  # fmt: skip
    version = save_version(conn, GV, dataset, columns)
    job = build(client, GV, dataset, version)
    assert (job["rows_loaded"], job["rows_rejected"]) == (1, 3)

    items = read_all(client, GV, dataset, "rejected", version=version, limit=1)
    assert items == [
        {"source_file": "a.csv", "source_row": 2, "column": None, "value": None, "reason": "duplicate_id"},
        {"source_file": "a.csv", "source_row": 3, "column": "Code", "value": "", "reason": "empty_not_allowed"},
        {"source_file": "b.csv", "source_row": 1, "column": "Marks", "value": "x", "reason": "cannot_convert"},
        {"source_file": "b.csv", "source_row": 1, "column": "Max", "value": "y", "reason": "cannot_convert"},
    ]


# --- errors -------------------------------------------------------------------------------------


def test_an_unbuilt_version_is_409(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    version = save_version(conn, GV, dataset, [col("Code", "student_id")])
    for response in (get(client, GV, dataset, version=version), get(client, GV, dataset),
                     get(client, GV, dataset, "rejected", version=version)):  # fmt: skip
        assert response.status_code == 409
        assert response.json()["type"].endswith("/not_built")


def test_a_dataset_with_rows_but_no_version_is_409(client, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    assert get(client, GV, dataset).status_code == 409


@pytest.mark.parametrize("kind", ["rows", "rejected"])
def test_unknown_datasets_and_versions_are_404(client, conn, add_raw_rows, kind):
    assert get(client, GV, "zz_nothing_here", kind, version=1).status_code == 404
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    save_version(conn, GV, dataset, [col("Code", "student_id")])
    assert get(client, GV, dataset, kind, version=9).status_code == 404


def test_another_groups_dataset_is_404(client, conn, add_raw_rows):
    dataset = add_raw_rows(SR, [{"Code": "S1"}])
    version = save_version(conn, SR, dataset, [col("Code", "student_id")])
    build(client, SR, dataset, version)
    assert get(client, SR, dataset, version=version).status_code == 200
    assert get(client, GV, dataset, version=version).status_code == 404
    assert get(client, GV, dataset).status_code == 404


@pytest.mark.parametrize(
    "params",
    [{"limit": 1001}, {"limit": 0}, {"limit": "ten"}, {"version": 0}, {"version": "one"}, {"cursor": "nonsense"},
     {"cursor": "x" * 300}],
)  # fmt: skip
def test_bad_parameters_are_422(client, conn, add_raw_rows, params):
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    version = save_version(conn, GV, dataset, [col("Code", "student_id")])
    build(client, GV, dataset, version)
    response = get(client, GV, dataset, **params)
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")


def test_rejected_needs_a_version(client):
    assert get(client, GV, "students", "rejected").status_code == 422


def test_a_page_retries_once_when_its_table_was_just_dropped(client, conn, add_raw_rows, monkeypatch):
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    version = save_version(conn, GV, dataset, [col("Code", "student_id")])
    build(client, GV, dataset, version)

    from app.db.repo import TenantRepo

    real = TenantRepo.get_build
    calls = []

    def stale_first(self, dataset, version):
        found = real(self, dataset, version)
        calls.append(1)
        if len(calls) == 1:  # the pointer a moment before a swap: its table is gone now
            return found | {"rows_table": "b_000000000000_rows"}
        return found

    monkeypatch.setattr(TenantRepo, "get_build", stale_first)
    response = get(client, GV, dataset, version=version)
    assert response.status_code == 200
    assert [r["student_id"] for r in response.json()["rows"]] == ["S1"]
    assert len(calls) == 2
