"""(Bonus) The term 2 scenario: Green Valley marks widen to decimal and the new version goes live."""

import psycopg
from psycopg.rows import dict_row

from app.config import Settings
from app.db.repo import TenantRepo
from app.services import activation
from app.worker import BuildWorkers
from tests.conftest import TERM2_PREFIX
from tests.support import seed_suggestion, suggest_with

GV2 = TERM2_PREFIX + "green_valley"


def test_term_2_marks_activate_over_term_1_and_roll_back(term2_versions, migrated_db, conn):
    v1 = term2_versions[("green_valley", "exam_marks")]
    v2 = suggest_with(conn, GV2, "exam_marks", seed_suggestion(2, "green_valley", "exam_marks"))["version"]
    build_now = BuildWorkers(Settings(_env_file=None, database_url=migrated_db)).build_now

    with psycopg.connect(migrated_db, row_factory=dict_row) as own:
        repo = TenantRepo(own, GV2)
        steps = [
            lambda: activation.activate(repo, "exam_marks", v1, build_now),
            lambda: activation.activate(repo, "exam_marks", v2, build_now),  # every v1 row kept, totals unchanged
            lambda: activation.rollback(repo, "exam_marks", v2),
        ]
        results = []
        for step in steps:
            results.append(step()["active_version"])
            own.commit()

    assert results == [v1, v2, v1]
    loaded = conn.execute(
        "SELECT version, rows_loaded FROM builds WHERE tenant_id = %s AND dataset = 'exam_marks' ORDER BY version",
        (GV2,),
    ).fetchall()
    # v1 (integer marks) rejects the term 2 decimals; v2 loads all 30,000 rows.
    assert {r["version"]: r["rows_loaded"] for r in loaded}[v2] == 30_000
