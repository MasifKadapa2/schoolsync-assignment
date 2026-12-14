from app.config import Settings
from app.db.pool import create_pool


def test_pool_connections_have_a_statement_timeout_and_dict_rows(migrated_db):
    settings = Settings(_env_file=None, database_url=migrated_db, statement_timeout_seconds=7)
    pool = create_pool(settings, min_size=1, max_size=2)
    pool.open(wait=True)
    try:
        with pool.connection() as conn:
            row = conn.execute("SELECT current_setting('statement_timeout') AS timeout").fetchone()
    finally:
        pool.close()

    assert row == {"timeout": "7s"}
