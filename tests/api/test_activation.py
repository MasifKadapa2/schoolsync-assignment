"""(Bonus) Activate and roll back versions without downtime."""

import threading

from tests.api.conftest import GV, headers
from tests.api.test_builds import build
from tests.api.test_reads import get
from tests.support import save_version


def col(name, meaning, type_="text", empty=True, pid=False) -> dict:
    return {"source_name": name, "meaning": meaning, "type": type_, "can_be_empty": empty, "part_of_id": pid}


CODE = col("Code", "student_id", empty=False, pid=True)
INT_MARKS, DEC_MARKS = col("Marks", "marks", "integer"), col("Marks", "marks", "decimal")


def post(client, dataset: str, version: int, action: str = "activate", tenant: str = GV):
    url = f"/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/{action}"
    return client.post(url, headers=headers(tenant))


def active(conn, dataset: str) -> int | None:
    row = conn.execute("SELECT active_version FROM datasets WHERE dataset = %s", (dataset,)).fetchone()
    return row["active_version"]


def view_rows(conn, dataset: str) -> list[dict]:
    from psycopg import sql

    from app.db.names import active_view

    dataset_id = conn.execute("SELECT id FROM datasets WHERE dataset = %s", (dataset,)).fetchone()["id"]
    query = sql.SQL('SELECT * FROM {} ORDER BY source_file COLLATE "C", source_row').format(active_view(dataset_id))
    return conn.execute(query).fetchall()


def test_activating_builds_if_needed_and_switches_readers(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Marks": "7"}, {"Code": "S2", "Marks": "9"}])
    v1 = save_version(conn, GV, dataset, [CODE, INT_MARKS])
    v2 = save_version(conn, GV, dataset, [CODE, DEC_MARKS])
    build(client, GV, dataset, v2)  # v2 is the highest built: it is what readers get by default

    response = post(client, dataset, v1)  # v1 has no build yet: activation builds it first
    assert response.status_code == 200, response.text
    assert response.json() == {"dataset": dataset, "active_version": v1}
    assert get(client, GV, dataset).json()["version"] == v1  # the active version wins over the highest
    assert [(r["student_id"], r["marks"]) for r in view_rows(conn, dataset)] == [("S1", 7), ("S2", 9)]
    jobs = conn.execute("SELECT status FROM build_jobs WHERE dataset = %s AND version = %s", (dataset, v1)).fetchall()
    assert [j["status"] for j in jobs] == ["succeeded"]  # the build it ran is a job like any other


def test_activating_the_active_version_does_nothing(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    v1 = save_version(conn, GV, dataset, [CODE])
    assert post(client, dataset, v1).status_code == 200
    again = post(client, dataset, v1)
    assert again.status_code == 200 and again.json()["active_version"] == v1
    logged = conn.execute("SELECT count(*) AS n FROM activations WHERE dataset = %s", (dataset,)).fetchone()["n"]
    assert logged == 1


def test_widening_integer_to_decimal_activates(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Marks": "7"}])
    v1 = save_version(conn, GV, dataset, [CODE, INT_MARKS])
    assert post(client, dataset, v1).status_code == 200
    add_raw_rows(GV, [("term2.csv", 1, {"Code": "S2", "Marks": "65.5"})], name=dataset)  # term 2 rows arrive
    v2 = save_version(conn, GV, dataset, [CODE, DEC_MARKS])

    assert post(client, dataset, v2).status_code == 200
    marks = [str(r["marks"]) for r in view_rows(conn, dataset)]  # the view's column type changed too
    assert marks == ["65.5", "7"]


def test_activation_is_refused_when_rows_would_be_lost(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Marks": "7"}, {"Code": "S2", "Marks": "x"}])
    v1 = save_version(conn, GV, dataset, [CODE, col("Marks", "marks")])  # text: loads both rows
    v2 = save_version(conn, GV, dataset, [CODE, INT_MARKS])  # integer: rejects S2
    assert post(client, dataset, v1).status_code == 200

    response = post(client, dataset, v2)
    assert response.status_code == 409
    problem = response.json()
    assert problem["type"].endswith("/activation_refused")
    assert problem["rows_lost"] == 1
    assert problem["sample_rows"] == [{"source_file": "test.csv", "source_row": 2}]
    assert active(conn, dataset) == v1


def test_activation_is_refused_when_a_total_would_change(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Marks": "7", "Max": "100"}])
    v1 = save_version(conn, GV, dataset, [CODE, INT_MARKS])
    v2 = save_version(conn, GV, dataset, [CODE, col("Max", "marks", "integer")])  # marks now read from Max
    assert post(client, dataset, v1).status_code == 200

    response = post(client, dataset, v2)
    assert response.status_code == 409
    assert response.json()["changed_totals"] == ["marks"]
    assert active(conn, dataset) == v1


def test_rollback_returns_to_the_version_active_before(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1", "Marks": "7"}])
    v1 = save_version(conn, GV, dataset, [CODE, INT_MARKS])
    v2 = save_version(conn, GV, dataset, [CODE, DEC_MARKS])
    post(client, dataset, v1)
    post(client, dataset, v2)

    response = post(client, dataset, v2, "rollback")
    assert response.status_code == 200
    assert response.json() == {"dataset": dataset, "active_version": v1}
    assert get(client, GV, dataset).json()["version"] == v1

    not_active = post(client, dataset, v2, "rollback")
    assert not_active.status_code == 409 and not_active.json()["type"].endswith("/not_active")
    nothing = post(client, dataset, v1, "rollback")
    assert nothing.status_code == 409 and nothing.json()["type"].endswith("/nothing_to_roll_back")


def test_unknown_versions_are_404(client, conn, add_raw_rows):
    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    save_version(conn, GV, dataset, [CODE])
    assert post(client, dataset, 9).status_code == 404
    assert post(client, dataset, 9, "rollback").status_code == 404
    assert post(client, "zz_nothing", 1).status_code == 404


def test_rebuilding_the_active_version_moves_the_view_and_frees_the_old_tables(client, conn, add_raw_rows):
    from app.db.builder import drop_retired

    dataset = add_raw_rows(GV, [{"Code": "S1"}])
    v1 = save_version(conn, GV, dataset, [CODE])
    post(client, dataset, v1)
    old = conn.execute("SELECT rows_table FROM builds WHERE dataset = %s", (dataset,)).fetchone()["rows_table"]
    add_raw_rows(GV, [("more.csv", 1, {"Code": "S2"})], name=dataset)
    build(client, GV, dataset, v1)

    assert [r["student_id"] for r in view_rows(conn, dataset)] == ["S2", "S1"]  # the view reads the new build
    conn.execute("UPDATE retired_tables SET retired_at = now() - interval '1 hour' WHERE table_name = %s", (old,))
    assert old in drop_retired(conn, grace_seconds=300)  # nothing depends on it any more


def test_readers_never_fail_or_mix_versions_during_activate_and_rollback(client, conn, add_raw_rows):
    """The graders' method: four readers loop on GET rows while versions switch back and forth."""
    dataset = add_raw_rows(GV, [{"Code": f"S{i}", "Marks": str(i)} for i in range(1, 301)])
    v1 = save_version(conn, GV, dataset, [CODE, INT_MARKS])
    post(client, dataset, v1)
    add_raw_rows(GV, [("term2.csv", i, {"Code": f"T{i}", "Marks": f"{i}.5"}) for i in range(1, 101)], name=dataset)
    v2 = save_version(conn, GV, dataset, [CODE, DEC_MARKS])
    build(client, GV, dataset, v2)
    expected_rows = {v1: 300, v2: 400}

    stop = threading.Event()
    seen: list[tuple] = []
    failures: list[str] = []

    def reader() -> None:
        while not stop.is_set():
            response = get(client, GV, dataset, limit=1000)
            if response.status_code != 200:
                failures.append(response.text)
                continue
            body = response.json()
            halves = any(isinstance(r["marks"], float) and r["marks"] % 1 for r in body["rows"])
            seen.append((body["version"], len(body["rows"]), halves))

    readers = [threading.Thread(target=reader) for _ in range(4)]
    for thread in readers:
        thread.start()
    for _ in range(5):
        assert post(client, dataset, v2).status_code == 200
        assert post(client, dataset, v2, "rollback").status_code == 200
    stop.set()
    for thread in readers:
        thread.join(timeout=30)

    assert not failures, failures[:3]
    assert {version for version, _, _ in seen} == {v1, v2}  # readers really saw both versions
    for version, count, halves in seen:
        assert count == expected_rows[version]  # never a mix of the two versions
        assert halves == (version == v2)
