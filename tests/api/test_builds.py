"""POST /datasets/{dataset}/builds and GET /jobs/{id}, with the service's real worker threads."""

import json
import time
import uuid
from pathlib import Path

import pytest

from tests.api.conftest import GV, SR, headers
from tests.support import save_version

ROOT = Path(__file__).resolve().parents[2]
CODE = {"source_name": "Code", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True}
MARKS = {"source_name": "Marks", "meaning": "marks", "type": "integer", "can_be_empty": True, "part_of_id": False}


def start(client, tenant: str, dataset: str, version) -> object:
    url = f"/v1/tenants/{tenant}/datasets/{dataset}/builds"
    return client.post(url, json={"version": version}, headers=headers(tenant))


def wait(client, tenant: str, job_id: str, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/v1/tenants/{tenant}/jobs/{job_id}", headers=headers(tenant)).json()
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in {timeout} s")


def build(client, tenant: str, dataset: str, version: int) -> dict:
    response = start(client, tenant, dataset, version)
    assert response.status_code == 202, response.text
    return wait(client, tenant, response.json()["job_id"])


def test_a_build_runs_in_the_background_and_reports_its_counts(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Marks": "7"}, {"Code": "S2", "Marks": "x"}, {"Code": "S1"}])
    version = save_version(conn, GV, dataset, [CODE, MARKS])

    response = start(client, GV, dataset, version)
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert uuid.UUID(job_id)

    job = wait(client, GV, job_id)
    assert job == {
        "job_id": job_id,
        "dataset": dataset,
        "version": version,
        "status": "succeeded",
        "rows_received": 3,
        "rows_loaded": 1,
        "rows_rejected": 2,
        "error": None,
    }


def test_building_twice_replaces_rather_than_adds(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": f"S{i}"} for i in range(1, 6)])
    version = save_version(conn, GV, dataset, [CODE])
    first, second = build(client, GV, dataset, version), build(client, GV, dataset, version)
    assert (first["rows_loaded"], second["rows_loaded"]) == (5, 5)
    assert first["job_id"] != second["job_id"]


def test_a_failed_build_says_why(client, conn, add_raw_rows, monkeypatch):
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    version = save_version(conn, GV, dataset, [CODE])

    def broken(*args, **kwargs):
        raise RuntimeError("disk full\nmore detail that is not shown")

    monkeypatch.setattr("app.worker.build_version", broken)
    job = build(client, GV, dataset, version)
    assert (job["status"], job["error"]) == ("failed", "build failed: disk full")
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (None, None, None)


@pytest.mark.parametrize("dataset, version", [("zz_no_such_dataset", 1), (None, 99)])
def test_an_unknown_version_is_404(client, conn, add_raw_rows, dataset, version):
    if dataset is None:
        dataset = add_raw_rows(GV, [{"Code": "S1"}])
        save_version(conn, GV, dataset, [CODE])
    response = start(client, GV, dataset, version)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.parametrize("version", [0, -1, "1", None, 1.5])
def test_an_invalid_version_is_422(client, version):
    assert start(client, GV, "students", version).status_code == 422


def test_another_groups_version_and_job_are_404(client, conn, add_raw_rows):
    dataset = add_raw_rows(SR, [{"Code": "S1"}])
    version = save_version(conn, SR, dataset, [CODE])
    assert start(client, GV, dataset, version).status_code == 404

    job = build(client, SR, dataset, version)
    assert client.get(f"/v1/tenants/{GV}/jobs/{job['job_id']}", headers=headers(GV)).status_code == 404


@pytest.mark.parametrize("job_id", ["not-a-uuid", str(uuid.uuid4()), "1 OR 1=1"])
def test_an_unknown_job_is_404(client, job_id):
    assert client.get(f"/v1/tenants/{GV}/jobs/{job_id}", headers=headers(GV)).status_code == 404


@pytest.mark.slow
def test_suggest_and_build_green_valley_attendance_end_to_end(seeded_db, client):
    columns = json.loads((ROOT / "suggestions" / "term_1" / "green_valley_attendance.json").read_text())["columns"]
    started = time.perf_counter()
    suggestion = client.post(
        f"/v1/tenants/{GV}/suggestions", json={"dataset": "attendance", "columns": columns}, headers=headers(GV)
    ).json()
    assert suggestion["decision"] == "approved"
    job = build(client, GV, "attendance", suggestion["version"])
    elapsed = time.perf_counter() - started

    assert (job["status"], job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (
        "succeeded",
        250_000,
        249_875,
        125,
    )
    assert elapsed < 40, f"took {elapsed:.1f} s"
