"""GET versions and GET versions/{n}."""

import uuid

from psycopg.types.json import Jsonb

from tests.api.conftest import GV, SR, headers

COLUMNS = [
    {"source_name": "Code", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True,
     "empty_values": []},
]  # fmt: skip


def save_version(conn, tenant: str, dataset: str, version: int, change_type: str) -> None:
    """Write a version straight to the database (the API that saves versions arrives in commit 9)."""
    suggestion_id = uuid.uuid4()
    conn.execute("INSERT INTO datasets (tenant_id, dataset) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tenant, dataset))
    conn.execute(
        "INSERT INTO suggestions (id, tenant_id, dataset, submitted, design, decision, result)"
        " VALUES (%s, %s, %s, '{}', '{}', 'approved', '{}')",
        (suggestion_id, tenant, dataset),
    )
    conn.execute(
        "INSERT INTO dataset_versions (tenant_id, dataset, version, columns, design_hash, change_type, suggestion_id)"
        " VALUES (%s, %s, %s, %s, 'hash', %s, %s)",
        (tenant, dataset, version, Jsonb(COLUMNS), change_type, suggestion_id),
    )


def test_a_dataset_with_rows_but_no_versions_lists_none(client, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "A"}])
    response = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions", headers=headers(GV))
    assert response.status_code == 200
    assert response.json() == {"dataset": dataset, "versions": []}


def test_a_dataset_with_neither_rows_nor_versions_is_404(client):
    assert client.get(f"/v1/tenants/{GV}/datasets/zz_nothing/versions", headers=headers(GV)).status_code == 404


def test_versions_are_listed_oldest_first_and_read_in_full(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "A"}])
    save_version(conn, GV, dataset, 2, "column_added")
    save_version(conn, GV, dataset, 1, "first_version")

    listed = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions", headers=headers(GV)).json()
    assert [(v["version"], v["change_type"]) for v in listed["versions"]] == [(1, "first_version"), (2, "column_added")]
    assert listed["versions"][0]["created_at"].endswith("+00:00")

    detail = client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions/2", headers=headers(GV))
    assert detail.status_code == 200
    body = detail.json()
    assert (body["dataset"], body["version"], body["change_type"]) == (dataset, 2, "column_added")
    assert body["columns"][0]["source_name"] == "Code"


def test_a_missing_version_is_404(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "A"}])
    save_version(conn, GV, dataset, 1, "first_version")
    assert client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions/9", headers=headers(GV)).status_code == 404


def test_another_groups_versions_are_invisible(client, conn, add_raw_rows):
    dataset = add_raw_rows(SR, [{"Code": "A"}])
    save_version(conn, SR, dataset, 1, "first_version")

    assert client.get(f"/v1/tenants/{SR}/datasets/{dataset}/versions/1", headers=headers(SR)).status_code == 200
    # Green Valley's key on its own path: the dataset is not there.
    assert client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions", headers=headers(GV)).status_code == 404
    assert client.get(f"/v1/tenants/{GV}/datasets/{dataset}/versions/1", headers=headers(GV)).status_code == 404
