"""School groups are kept apart on every route: no key is 401, and another group's data is 404.

The route table below is checked against the app itself, so a new route cannot be added without
an isolation case here.
"""

from pathlib import Path

import pytest

from tests.api.conftest import GV, SR, headers
from tests.api.test_builds import build
from tests.api.test_suggestions import suggest
from tests.support import save_version

ROOT = Path(__file__).resolve().parents[2]
CODE = {"source_name": "Code", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True}

# (method, path under /v1/tenants/{tenant}, body). {d}, {v}, {sid} and {job} are Sunrise's real data.
ROUTES = [
    ("GET", "/datasets/{d}/versions", None),
    ("GET", "/datasets/{d}/versions/{v}", None),
    ("POST", "/suggestions", {"dataset": "{d}", "columns": [CODE]}),
    ("GET", "/suggestions/{sid}", None),
    ("POST", "/suggestions/{sid}/approve", {}),
    ("POST", "/datasets/{d}/builds", {"version": 1}),
    ("GET", "/jobs/{job}", None),
    ("GET", "/datasets/{d}/rows", None),
    ("GET", "/datasets/{d}/rejected?version={v}", None),
    ("POST", "/joins/check", {"left": {"dataset": "{d}", "column": "student_id"},
                              "right": {"dataset": "{d}", "column": "student_id"}}),
    ("POST", "/datasets/{d}/versions/{v}/activate", None),
    ("POST", "/datasets/{d}/versions/{v}/rollback", None),
]  # fmt: skip


@pytest.fixture(scope="module")
def sunrise_data(client, migrated_db):
    """A Sunrise dataset with a version, a build, a job and a suggestion that needs review."""
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    with psycopg.connect(migrated_db, autocommit=True, row_factory=dict_row) as conn:
        dataset = "zz_isolation_sunrise"
        conn.execute("DELETE FROM raw_records WHERE tenant_id = %s AND dataset = %s", (SR, dataset))
        conn.execute(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
            " VALUES (%s, %s, 'test.csv', 1, %s), (%s, %s, 'test.csv', 2, %s)",
            (SR, dataset, Jsonb({"Code": "S1"}), SR, dataset, Jsonb({"Code": "S1"})),
        )
        version = save_version(conn, SR, dataset, [CODE])
    job = build(client, SR, dataset, version)
    review = suggest(client, SR, dataset, [CODE])  # Code repeats: needs_review
    assert review["decision"] == "needs_review"
    return {"d": dataset, "v": str(version), "sid": review["suggestion_id"], "job": job["job_id"]}


def fill(value, data: dict):
    if isinstance(value, str):
        for key, real in data.items():
            value = value.replace("{" + key + "}", real)
        return value
    if isinstance(value, dict):
        return {k: fill(v, data) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, data) for v in value]
    return value


def call(client, method: str, tenant: str, path: str, body, key_of: str | None):
    url = f"/v1/tenants/{tenant}{path}"
    request_headers = headers(key_of) if key_of else {}
    return client.request(method, url, json=body, headers=request_headers)


def test_the_service_serves_exactly_the_contracts_routes(app):
    import yaml

    contract = yaml.safe_load((ROOT / "openapi.yaml").read_text())["paths"]
    expected = {(m.upper(), p) for p, ops in contract.items() for m in ops if m in ("get", "post", "put", "delete")}
    served = {(m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops}
    assert served - {("GET", "/health")} == expected  # /health is ours, for load balancers


def test_every_tenant_route_has_an_isolation_case(app):
    prefix = "/v1/tenants/{tenant}"
    served = {
        (method.upper(), path.removeprefix(prefix))
        for path, operations in app.openapi()["paths"].items()
        if path.startswith(prefix)
        for method in operations
    }
    covered = {(m, p.split("?")[0].replace("{d}", "{dataset}").replace("{v}", "{version}")
                .replace("{sid}", "{suggestion_id}").replace("{job}", "{job_id}")) for m, p, _ in ROUTES}  # fmt: skip
    assert served == covered


@pytest.mark.parametrize("method, path, body", ROUTES, ids=[f"{m} {p}" for m, p, _ in ROUTES])
def test_isolation(client, sunrise_data, method, path, body):
    path, body = fill(path, sunrise_data), fill(body, sunrise_data)

    # Sunrise's own key works (not 401 or 404), so the refusals below are about the key alone.
    assert call(client, method, SR, path, body, key_of=SR).status_code not in (401, 404)

    no_key = call(client, method, SR, path, body, key_of=None)
    assert no_key.status_code == 401
    assert no_key.headers["content-type"].startswith("application/problem+json")

    wrong_key = client.request(method, f"/v1/tenants/{SR}{path}", json=body, headers={"X-Api-Key": "not-a-key"})
    assert wrong_key.status_code == 401

    other_group = call(client, method, SR, path, body, key_of=GV)  # Green Valley's key, Sunrise's path
    assert other_group.status_code == 404
    assert other_group.json()["detail"] == "No such resource for this school group."


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("GET", "/suggestions/{sid}", None),
        ("POST", "/suggestions/{sid}/approve", {}),
        ("GET", "/jobs/{job}", None),
        ("GET", "/datasets/{d}/versions", None),
        ("GET", "/datasets/{d}/rows", None),
        ("POST", "/datasets/{d}/builds", {"version": 1}),
        ("POST", "/joins/check", {"left": {"dataset": "{d}", "column": "student_id"},
                                  "right": {"dataset": "{d}", "column": "student_id"}}),
    ],
)  # fmt: skip
def test_another_groups_ids_on_your_own_path_are_404(client, sunrise_data, method, path, body):
    path, body = fill(path, sunrise_data), fill(body, sunrise_data)
    assert call(client, method, GV, path, body, key_of=GV).status_code == 404


def test_a_404_for_another_group_looks_like_one_for_nothing(client):
    theirs = client.get(f"/v1/tenants/{SR}/datasets/students/versions", headers=headers(GV)).json()
    nobody = client.get("/v1/tenants/no_such_group/datasets/students/versions", headers=headers(GV)).json()
    assert {k: v for k, v in theirs.items() if k != "request_id"} == {
        k: v for k, v in nobody.items() if k != "request_id"
    }
