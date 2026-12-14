"""Local development only: remove everything the service and the loader created.

Runs every migration's downgrade, then drops raw_records, so `make migrate seed` starts from
scratch (for example, to go back to term 1 after loading term 2). Asks before doing anything
unless --yes is given.

    python -m app.tools.reset_db [--yes]
"""

import argparse

import psycopg
from alembic import command
from alembic.config import Config

from app.config import Settings


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args()

    url = Settings().database_url
    with psycopg.connect(url) as conn:
        database = conn.info.dbname
    if not args.yes:
        answer = input(f"Delete all SchoolSync tables and raw rows in database {database!r}? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1

    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.downgrade(config, "base")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS raw_records")
    print(f"Database {database!r} is empty. Run: make migrate seed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
