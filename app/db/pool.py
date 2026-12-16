"""Connection pool for API requests.

Each request borrows a connection and gives it back. Every connection in this pool gets a
statement timeout, so one runaway query cannot hold the database; build workers use their own
connections with a longer limit (app/worker.py).
"""

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import Settings


def create_pool(settings: Settings, *, min_size: int = 1, max_size: int = 10) -> ConnectionPool:
    """A closed pool; call `.open()` at start-up and `.close()` at shutdown."""
    timeout_ms = settings.statement_timeout_seconds * 1000
    return ConnectionPool(
        settings.database_url,
        min_size=min_size,
        max_size=max_size,
        kwargs={
            "row_factory": dict_row,
            "application_name": "schoolsync-api",
            "options": f"-c statement_timeout={timeout_ms}",
        },
        check=ConnectionPool.check_connection,
        open=False,
        name="api",
    )
