import uuid

import psycopg
import pytest
from alembic import command

from tests.support import alembic_config

OUR_TABLES = {
    "datasets",
    "suggestions",
    "check_failures",
    "dataset_versions",
    "build_jobs",
    "builds",
    "retired_tables",
    "activations",
}


def public_tables(conn) -> set[str]:
    rows = conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
    return {row["table_name"] for row in rows}


def schemas(conn) -> set[str]:
    return {row["schema_name"] for row in conn.execute("SELECT schema_name FROM information_schema.schemata")}


def test_upgrade_on_an_empty_database_creates_everything(conn):
    assert OUR_TABLES | {"raw_records", "alembic_version"} <= public_tables(conn)
    assert {"ss", "clean"} <= schemas(conn)


def test_saved_versions_cannot_be_changed(conn):
    tenant, suggestion_id = f"zz_{uuid.uuid4().hex[:8]}", uuid.uuid4()
    conn.execute("INSERT INTO datasets (tenant_id, dataset) VALUES (%s, 'marks')", (tenant,))
    conn.execute(
        "INSERT INTO suggestions (id, tenant_id, dataset, submitted, design, decision, result)"
        " VALUES (%s, %s, 'marks', '{}', '{}', 'approved', '{}')",
        (suggestion_id, tenant),
    )
    conn.execute(
        "INSERT INTO dataset_versions (tenant_id, dataset, version, columns, design_hash, change_type,"
        " suggestion_id) VALUES (%s, 'marks', 1, '[]', 'h', 'first_version', %s)",
        (tenant, suggestion_id),
    )

    with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        conn.execute("UPDATE dataset_versions SET design_hash = 'other' WHERE tenant_id = %s", (tenant,))
    with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        conn.execute("DELETE FROM dataset_versions WHERE tenant_id = %s", (tenant,))


@pytest.mark.wipes_database
def test_downgrade_keeps_raw_records_and_upgrade_restores_the_rest(conn, migrated_db):
    raw_id = conn.execute(
        "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
        " VALUES ('zz_tenant', 'zz_keep', 'keep.csv', 1, '{\"A\": \"1\"}') RETURNING id"
    ).fetchone()["id"]
    config = alembic_config(migrated_db)

    command.downgrade(config, "base")
    assert not public_tables(conn) & OUR_TABLES
    assert not schemas(conn) & {"ss", "clean"}
    assert conn.execute("SELECT 1 FROM raw_records WHERE id = %s", (raw_id,)).fetchone() is not None

    command.upgrade(config, "head")
    assert OUR_TABLES.issubset(public_tables(conn))


def test_the_seed_loads_into_the_test_database(seeded_db):
    with psycopg.connect(seeded_db) as conn:
        row = conn.execute("SELECT count(*) FROM raw_records WHERE tenant_id IN ('green_valley', 'sunrise')").fetchone()
    assert row[0] == 371_415
