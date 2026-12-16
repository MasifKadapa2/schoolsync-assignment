"""The build queue and worker housekeeping, against the database."""

import threading
import time

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app.config import Settings
from app.db import queue
from app.db.builder import drop_retired
from app.db.repo import TenantRepo
from app.services.builds import get_job
from app.worker import BuildWorkers
from tests.support import save_version

T = "zz_tenant"
CODE = {"source_name": "Code", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True}


def test_counts_are_null_while_a_job_is_queued(migrated_db, conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1"}])
    version = save_version(conn, T, dataset, [CODE])
    # Uncommitted, so no worker can see it: we read it back in its own transaction.
    with psycopg.connect(migrated_db, row_factory=dict_row) as own:
        job_id = queue.enqueue(own, T, dataset, version)
        job = get_job(TenantRepo(own, T), str(job_id))
        own.rollback()
    assert (job["status"], job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (
        "queued",
        None,
        None,
        None,
    )


def test_two_workers_never_take_the_same_job(migrated_db, conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1"}])
    version = save_version(conn, T, dataset, [CODE])
    jobs = {queue.enqueue(conn, T, dataset, version) for _ in range(40)}
    claimed: dict[str, list] = {"a": [], "b": []}
    start = threading.Barrier(2)

    def worker(name: str) -> None:
        with psycopg.connect(migrated_db, autocommit=True, row_factory=dict_row) as own:
            start.wait()
            while (job := queue.claim(own)) is not None:
                claimed[name].append(job["id"])

    threads = [threading.Thread(target=worker, args=(name,)) for name in claimed]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    mine = set(claimed["a"]) & jobs, set(claimed["b"]) & jobs
    assert not (mine[0] & mine[1])
    # The service's own workers may claim some too (they run in this test session); whoever
    # claimed a job, it was claimed exactly once.
    attempts = conn.execute("SELECT id, attempts FROM build_jobs WHERE id = ANY(%s)", (list(jobs),)).fetchall()
    assert {r["attempts"] for r in attempts} == {1}


def test_a_job_whose_worker_died_is_requeued_then_given_up(migrated_db, conn, add_raw_rows):
    dataset = add_raw_rows(T, [{"Code": "S1"}])
    version = save_version(conn, T, dataset, [CODE])
    with psycopg.connect(migrated_db, row_factory=dict_row) as own:  # uncommitted: invisible to workers
        quiet, fresh, worn_out = (queue.enqueue(own, T, dataset, version) for _ in range(3))
        own.execute(
            "UPDATE build_jobs SET status = 'running', rows_received = 5,"
            " heartbeat_at = now() - CASE WHEN id = %(fresh)s THEN interval '1 second' ELSE interval '1 hour' END,"
            " attempts = CASE WHEN id = %(worn)s THEN %(max)s ELSE 1 END WHERE id = ANY(%(ids)s)",
            {"fresh": fresh, "worn": worn_out, "max": queue.MAX_ATTEMPTS, "ids": [quiet, fresh, worn_out]},
        )
        recovered = {r["id"]: r["status"] for r in queue.recover_stale(own, quiet_seconds=120)}
        rows = {
            r["id"]: r for r in own.execute("SELECT * FROM build_jobs WHERE id = ANY(%s)", ([quiet, fresh, worn_out],))
        }
        own.rollback()

    assert recovered == {quiet: "queued", worn_out: "failed"}
    assert rows[quiet]["rows_received"] is None
    assert rows[fresh]["status"] == "running"
    assert "not retried again" in rows[worn_out]["error"]


def test_the_janitor_drops_tables_only_after_the_grace_period(migrated_db, conn):
    names = ["b_00000000aaaa_rows", "b_00000000bbbb_rows"]
    for name in names:
        conn.execute(sql.SQL("CREATE TABLE clean.{} (x int)").format(sql.Identifier(name)))
    conn.execute(
        "INSERT INTO retired_tables (table_name, retired_at) VALUES (%s, now() - interval '1 hour'), (%s, now())",
        names,
    )
    dropped = drop_retired(conn, grace_seconds=300)

    assert names[0] in dropped and names[1] not in dropped
    exists = conn.execute("SELECT to_regclass('clean.b_00000000bbbb_rows') IS NOT NULL AS found").fetchone()
    assert exists["found"]
    assert conn.execute("SELECT to_regclass('clean.b_00000000aaaa_rows')").fetchone()["to_regclass"] is None
    conn.execute("DROP TABLE clean.b_00000000bbbb_rows")
    conn.execute("DELETE FROM retired_tables WHERE table_name = %s", (names[1],))


def test_workers_start_and_stop_cleanly(migrated_db):
    settings = Settings(_env_file=None, database_url=migrated_db, build_workers=2, job_poll_seconds=0.05)
    workers = BuildWorkers(settings)
    workers.start()
    time.sleep(0.2)
    started = time.monotonic()
    workers.stop(timeout=10)
    assert time.monotonic() - started < 5
    assert not [
        t for t in threading.enumerate() if t.name.startswith("build-") and t.is_alive() and t in workers._threads
    ]
