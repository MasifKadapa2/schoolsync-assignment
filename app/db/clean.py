"""Reading pages from a build's clean tables. Table names come from the builds row and are
checked again by names.build_table; column names come from the version's meanings."""

from typing import Any

from psycopg import Connection, sql

from app.db.names import build_table, clean_column
from app.rules.joins import JoinStats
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


def join_stats(conn: Connection, left_table: str, left_column: str, right_table: str, right_column: str) -> JoinStats:
    """Measure a join on one column of each clean table, in one query.

    Empty values are NULL in clean tables, and NULL never equals anything, so empty values never
    match. Values compare typed, exactly as stored (text already trimmed).
    """
    query = sql.SQL(
        "WITH l AS (SELECT {lcol} AS k FROM {ltable}),"
        " r AS (SELECT {rcol} AS k FROM {rtable}),"
        " rc AS (SELECT k, count(*) AS n FROM r WHERE k IS NOT NULL GROUP BY k)"
        " SELECT (SELECT count(*) FROM l) AS left_rows,"
        "  (SELECT count(*) FROM r) AS right_rows,"
        "  NOT EXISTS (SELECT 1 FROM l WHERE k IS NOT NULL GROUP BY k HAVING count(*) > 1) AS left_unique,"
        "  NOT EXISTS (SELECT 1 FROM rc WHERE n > 1) AS right_unique,"
        "  (SELECT count(k) FROM l) AS left_non_empty,"
        "  (SELECT count(*) FROM l JOIN rc USING (k)) AS left_matched,"
        "  EXISTS (SELECT 1 FROM l JOIN rc USING (k) WHERE rc.n > 1) AS double_counts"
    ).format(
        lcol=clean_column(left_column),
        ltable=build_table(left_table),
        rcol=clean_column(right_column),
        rtable=build_table(right_table),
    )
    return JoinStats(**conn.execute(query).fetchone())
