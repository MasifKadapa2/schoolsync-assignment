"""The only place a name becomes an SQL identifier.

Names that come from clients (source columns, dataset names, tenants) are never identifiers:
they travel as query parameters. The identifiers we do write are ones we generate (temporary
column names, build table names) or pick from a fixed list (meanings). Each helper checks the
name against what it expects before quoting it, so a slip elsewhere raises instead of reaching SQL.
"""

import re

from psycopg import sql

from app.rules.model import MEANINGS

_GENERATED = re.compile(r"^[a-z][a-z0-9_]{0,62}$")  # names our own code makes up


def generated(name: str) -> sql.Identifier:
    """A column or table name our code made up, such as v0 or id_empty."""
    if not _GENERATED.fullmatch(name):
        raise ValueError(f"refusing unexpected identifier {name!r}")
    return sql.Identifier(name)


def clean_column(meaning: str) -> sql.Identifier:
    """A clean-table column: named by its meaning, which comes from a fixed list."""
    if meaning not in MEANINGS:
        raise ValueError(f"refusing unexpected column {meaning!r}")
    return sql.Identifier(meaning)
