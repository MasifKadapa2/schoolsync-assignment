"""Fixtures shared by the database and API tests.

The given public tests live under this folder too, and may run in an environment that has only
their own requirements. So nothing heavy is imported at module level: each fixture imports what
it needs, and none of them is used unless a test asks for it.

Database fixtures use TEST_DATABASE_URL (from the environment or .env), never DATABASE_URL. The
first thing they do is wipe it, so they refuse to run if it is the same database as DATABASE_URL.
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TENANTS_FILE = ROOT / "seed" / "tenants.json"


def pytest_collection_modifyitems(config, items):
    """Run tests marked wipes_database last: they drop the tables that session fixtures filled."""
    items.sort(key=lambda item: item.get_closest_marker("wipes_database") is not None)  # stable sort


@pytest.fixture(scope="session")
def database_url() -> str:

    from tests.support import DbTestSettings

    settings = DbTestSettings()
    url = settings.test_database_url
    if not url:
        pytest.fail("Set TEST_DATABASE_URL (see .env.example) to run the database tests.")
    if settings.database_url and _same_database(url, settings.database_url):
        pytest.fail("Refusing to wipe the service's database: TEST_DATABASE_URL must be a separate database.")
    return url


def _same_database(first: str, second: str) -> bool:
    """Both URLs reach the same database: same server port and database name, as the server reports."""
    import psycopg

    def identity(url: str) -> tuple:
        with psycopg.connect(url) as conn:
            return conn.execute("SELECT current_database(), current_setting('port')").fetchone()

    try:
        return identity(first) == identity(second)
    except psycopg.OperationalError:
        return False  # the service's database is unreachable, so it cannot be the one being wiped


@pytest.fixture(scope="session")
def migrated_db(database_url: str) -> str:
    """An empty test database with every migration applied. Returns its URL."""
    import psycopg
    from alembic import command

    from tests.support import alembic_config

    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS clean CASCADE")
        conn.execute("DROP SCHEMA IF EXISTS ss CASCADE")
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    command.upgrade(alembic_config(database_url), "head")
    return database_url


@pytest.fixture(scope="session")
def seeded_db(migrated_db: str) -> str:
    """The migrated test database with the term 1 seed loaded (a few seconds, once per run)."""
    from tests.support import load_seed

    load_seed(migrated_db, term=1)
    return migrated_db


TERM2_PREFIX = "t2_"  # term 2 tests use school groups t2_green_valley and t2_sunrise


@pytest.fixture(scope="session")
def term2_versions(seeded_db: str) -> dict[tuple[str, str], int]:
    """Term 2 as it happens: under the t2_ school groups, term 1 rows arrive and every term 1 design
    is saved (approved as a person would), then term 2 rows arrive. The term 1 groups keep term 1
    only. Returns the term 1 version of each seed table, by (green_valley | sunrise, dataset).
    """
    from tests.support import load_seed_as, save_term_1_versions

    load_seed_as(seeded_db, term=1, prefix=TERM2_PREFIX)
    versions = save_term_1_versions(seeded_db, prefix=TERM2_PREFIX)
    load_seed_as(seeded_db, term=2, prefix=TERM2_PREFIX)
    return versions


@pytest.fixture
def conn(migrated_db: str):
    """An autocommit connection to the test database, returning rows as dicts."""
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(migrated_db, autocommit=True, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture(scope="session")
def app(migrated_db: str):
    """The service, configured for the test database."""
    from app.config import Settings
    from app.main import create_app

    return create_app(Settings(_env_file=None, database_url=migrated_db, tenants_file=TENANTS_FILE))


@pytest.fixture(scope="session")
def client(app):
    """An HTTP client for the service, in memory: start-up and shutdown run as on a real server."""
    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def add_raw_rows(conn):
    """Insert raw rows for a new, uniquely named dataset (like the public kit) and return its name.

    rows: dicts (numbered from 1 in source_file), or (source_file, source_row, dict) tuples.
    """
    import uuid

    from psycopg.types.json import Jsonb

    def add(tenant: str, rows: list, name: str | None = None, source_file: str = "test.csv") -> str:
        name = name or f"zz_{uuid.uuid4().hex[:10]}"
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
                " VALUES (%s, %s, %s, %s, %s)",
                [
                    (tenant, name, *row[:2], Jsonb(row[2]))
                    if isinstance(row, tuple)
                    else (tenant, name, source_file, i, Jsonb(row))
                    for i, row in enumerate(rows, 1)
                ],
            )
        return name

    return add
