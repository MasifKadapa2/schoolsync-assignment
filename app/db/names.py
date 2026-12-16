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


_BUILD_TABLE = re.compile(r"^b_[0-9a-f]{12}_(rows|rejected)$")  # the same rule as the builds table's CHECK


def build_table(name: str) -> sql.Composed:
    """A clean table, schema-qualified: clean.b_<12 hex>_rows or clean.b_<12 hex>_rejected.

    The name comes from a random build ID, never from client data, and is checked again here
    before every use, including names read back from the builds table.
    """
    if not _BUILD_TABLE.fullmatch(name):
        raise ValueError(f"refusing unexpected build table {name!r}")
    return sql.SQL("clean.{}").format(sql.Identifier(name))


def active_view(dataset_id: int) -> sql.Composed:
    """The stable view of a dataset's active version: clean.ds_<datasets.id>_active.

    Named from the dataset's numeric ID, so no client string is ever part of it.
    """
    if not isinstance(dataset_id, int) or isinstance(dataset_id, bool) or dataset_id < 1:
        raise ValueError(f"refusing unexpected dataset id {dataset_id!r}")
    return sql.SQL("clean.{}").format(sql.Identifier(f"ds_{dataset_id}_active"))
