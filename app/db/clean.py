"""Reading pages from a build's clean tables. Table names come from the builds row and are
checked again by names.build_table; column names come from the version's meanings."""

from typing import Any

from psycopg import Connection, sql

from app.db.names import build_table, clean_column
from app.rules.model import Design


def rows_page(conn: Connection, table: str, design: Design, after_seq: int, limit: int) -> list[dict[str, Any]]:
    """Up to `limit` rows after `after_seq`, each as {"_seq": n, "row": {...}}.

    PostgreSQL writes each row as JSON itself (row_to_json keeps the column order): bigint and
    numeric become JSON numbers, date becomes "YYYY-MM-DD", boolean true/false, NULL null.
    """
    fields = [sql.SQL("t.source_file"), sql.SQL("t.source_row")] + [
        sql.SQL("t.{}").format(clean_column(c.meaning)) for c in design.columns
    ]
    query = sql.SQL(
        "SELECT t._seq, row_to_json(r) AS row FROM {table} t CROSS JOIN LATERAL (SELECT {fields}) r"
        " WHERE t._seq > %s ORDER BY t._seq LIMIT %s"
    ).format(table=build_table(table), fields=sql.SQL(", ").join(fields))
    return conn.execute(query, (after_seq, limit)).fetchall()


def rejected_page(conn: Connection, table: str, after_seq: int, limit: int) -> list[dict[str, Any]]:
    query = sql.SQL(
        'SELECT _seq, source_file, source_row, "column", value, reason FROM {table}'
        " WHERE _seq > %s ORDER BY _seq LIMIT %s"
    ).format(table=build_table(table))
    return conn.execute(query, (after_seq, limit)).fetchall()
