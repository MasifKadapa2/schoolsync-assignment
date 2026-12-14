"""Fixtures for tests that need PostgreSQL.

They use TEST_DATABASE_URL (from the environment or .env), never DATABASE_URL, and refuse to
run unless the database's name contains "test", because the first thing they do is wipe it.
"""

import psycopg
import pytest
from alembic import command

from tests.db.support import DbTestSettings, alembic_config, load_seed


@pytest.fixture(scope="session")
def database_url() -> str:
    url = DbTestSettings().test_database_url
    if not url:
        pytest.fail("Set TEST_DATABASE_URL (see .env.example) to run the database tests.")
    with psycopg.connect(url) as conn:
        name = conn.info.dbname
    if "test" not in name:
        pytest.fail(f"Refusing to wipe database {name!r}: a test database's name must contain 'test'.")
    return url


@pytest.fixture(scope="session")
def migrated_db(database_url: str) -> str:
    """An empty test database with every migration applied. Returns its URL."""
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
    load_seed(migrated_db, term=1)
    return migrated_db


@pytest.fixture
def conn(migrated_db: str):
    """An autocommit connection to the test database, returning rows as dicts."""
    with psycopg.connect(migrated_db, autocommit=True, row_factory=psycopg.rows.dict_row) as connection:
        yield connection
