"""The cast functions are the one definition of converting values, so they get exhaustive cases.

Each case runs the same SQL the service uses: trim first, then cast.
"""

import datetime as dt
import time
from decimal import Decimal

import pytest
from psycopg import sql

from app.db.casting import DATE_FUNCTIONS, cast_expression, swapped_format

NO = None  # "does not convert"


def cast(conn, raw: str | None, column_type: str, date_format: str | None = None):
    value = sql.SQL("ss.trim_ws({}::text)").format(sql.Placeholder())
    query = sql.SQL("SELECT {} AS v").format(cast_expression(value, column_type, date_format))
    return conn.execute(query, (raw,)).fetchone()["v"]


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("0", 0),
        ("-12", -12),
        ("+5", 5),
        ("0078", 78),
        (" 42 ", 42),
        ("\t7\n", 7),
        (" 9 ", 9),  # non-breaking spaces from a spreadsheet
        ("123456789012345678", 123456789012345678),  # 18 digits: the most we accept
        ("12.0", NO),
        ("1,000", NO),
        ("1e3", NO),
        ("AB", NO),
        ("", NO),
        ("+", NO),
        ("- 5", NO),
        ("١٢", NO),  # Arabic-Indic digits: \d would accept these, [0-9] does not
        ("1234567890123456789", NO),  # 19 digits
        ("99999999999999999999", NO),  # would overflow bigint: rejected, never an error
    ],
)
def test_integer(conn, raw, expected):
    assert cast(conn, raw, "integer") == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("78.5", Decimal("78.5")),
        (".5", Decimal("0.5")),
        ("100", Decimal("100")),
        ("-0.25", Decimal("-0.25")),
        ("+3.0", Decimal("3.0")),
        ("0078.50", Decimal("78.50")),
        ("78,5", NO),
        (".", NO),
        ("78.", NO),
        ("1e3", NO),
        ("--1", NO),
        ("AB", NO),
        ("1" * 1001, NO),  # absurdly long: rejected, never an error
    ],
)
def test_decimal(conn, raw, expected):
    assert cast(conn, raw, "decimal") == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Y", True),
        ("yes", True),
        ("TRUE", True),
        ("t", True),
        ("1", True),
        ("N", False),
        ("No", False),
        ("false", False),
        ("F", False),
        ("0", False),
        (" y ", True),
        ("P", NO),
        ("2", NO),
        ("ye", NO),
        ("", NO),
    ],
)
def test_boolean(conn, raw, expected):
    assert cast(conn, raw, "boolean") == expected


@pytest.mark.parametrize(
    "date_format, raw, expected",
    [
        ("DD/MM/YYYY", "15/06/2026", dt.date(2026, 6, 15)),
        ("DD/MM/YYYY", "29/02/2028", dt.date(2028, 2, 29)),  # leap year
        ("DD/MM/YYYY", "29/02/2000", dt.date(2000, 2, 29)),  # divisible by 400: leap
        ("DD/MM/YYYY", "29/02/1900", NO),  # divisible by 100 only: not leap
        ("DD/MM/YYYY", "29/02/2026", NO),
        ("DD/MM/YYYY", "31/02/2026", NO),
        ("DD/MM/YYYY", "31/04/2026", NO),
        ("DD/MM/YYYY", "00/01/2026", NO),
        ("DD/MM/YYYY", "01/13/2026", NO),
        ("DD/MM/YYYY", "31/12/0000", NO),  # there is no year 0
        ("DD/MM/YYYY", "5/7/2026", NO),  # exactly two digits for day and month
        ("DD/MM/YYYY", "2026-06-16", NO),  # the 125 bad Green Valley dates look like this
        ("DD/MM/YYYY", "15-06-2026", NO),
        ("MM/DD/YYYY", "06/15/2026", dt.date(2026, 6, 15)),
        ("MM/DD/YYYY", "15/06/2026", NO),
        ("DD-MM-YYYY", "15-06-2026", dt.date(2026, 6, 15)),
        ("DD-MM-YYYY", "15/06/2026", NO),
        ("MM-DD-YYYY", "06-15-2026", dt.date(2026, 6, 15)),
        ("YYYY-MM-DD", "2026-06-16", dt.date(2026, 6, 16)),
        ("YYYY-MM-DD", "2026-6-16", NO),
        ("YYYY-MM-DD", "16/06/2026", NO),
        ("DD-Mon-YYYY", "05-Jul-2026", dt.date(2026, 7, 5)),
        ("DD-Mon-YYYY", "31-Dec-2026", dt.date(2026, 12, 31)),
        ("DD-Mon-YYYY", "29-Feb-2026", NO),
        ("DD-Mon-YYYY", "05-JUL-2026", NO),  # the month must be written exactly
        ("DD-Mon-YYYY", "05-jul-2026", NO),
        ("DD-Mon-YYYY", "05-Foo-2026", NO),
        ("DD-Mon-YYYY", "5-Jul-2026", NO),
        ("DD/MM/YYYY", " 15/06/2026 ", dt.date(2026, 6, 15)),  # trimmed first
        ("DD/MM/YYYY", "", NO),
    ],
)
def test_date(conn, date_format, raw, expected):
    assert cast(conn, raw, "date", date_format) == expected


def test_text_is_only_trimmed(conn):
    assert cast(conn, "  000123 ", "text") == "000123"  # leading zeros kept


@pytest.mark.parametrize(
    "raw, empty_values, expected",
    [
        (None, [], True),  # key missing from the row
        ("", [], True),
        ("   ", [], True),  # only whitespace
        ("AB", ["AB"], True),
        (" AB ", ["AB"], True),  # trimmed before comparing
        ("ab", ["AB"], False),  # empty_values match exactly
        ("78", ["AB"], False),
        ("0", [], False),  # zero is a value, not empty
    ],
)
def test_is_empty(conn, raw, empty_values, expected):
    row = conn.execute("SELECT ss.is_empty(ss.trim_ws(%s::text), %s::text[]) AS e", (raw, empty_values))
    assert row.fetchone()["e"] is expected


def test_a_date_valid_both_ways_converts_with_its_swapped_format_too(conn):
    """How date_ambiguous works: 05/07/2026 is a real date read either way; 15/06/2026 is not."""
    assert swapped_format("DD/MM/YYYY") == "MM/DD/YYYY"
    assert swapped_format("YYYY-MM-DD") is None
    assert cast(conn, "05/07/2026", "date", "MM/DD/YYYY") == dt.date(2026, 5, 7)
    assert cast(conn, "05/05/2026", "date", "MM/DD/YYYY") == dt.date(2026, 5, 5)  # same either way
    assert cast(conn, "15/06/2026", "date", "MM/DD/YYYY") is None


def test_unknown_types_and_formats_never_reach_sql():
    with pytest.raises(ValueError, match="column type"):
        cast_expression(sql.Placeholder(), "number")
    with pytest.raises(ValueError, match="date format"):
        cast_expression(sql.Placeholder(), "date", "DD.MM.YYYY'); DROP TABLE raw_records; --")


ALL_CAST_FUNCTIONS = ["cast_integer", "cast_decimal", "cast_boolean", *DATE_FUNCTIONS.values()]


@pytest.mark.parametrize("function", ALL_CAST_FUNCTIONS)
def test_functions_are_inlined_into_the_query(conn, function):
    """No per-row function call: the plan shows the function's body, not its name."""
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS inline_probe (v text)")
    query = sql.SQL("EXPLAIN (VERBOSE, COSTS OFF) SELECT ss.{}(ss.trim_ws(v)) FROM inline_probe")
    plan = "\n".join(row["QUERY PLAN"] for row in conn.execute(query.format(sql.Identifier(function))))
    assert "ss." not in plan, plan


def test_all_green_valley_attendance_dates_cast_in_under_two_seconds(seeded_db, conn):
    started = time.perf_counter()
    row = conn.execute(
        "SELECT count(*) AS rows, count(*) FILTER (WHERE ss.cast_date_dmy_slash(ss.trim_ws(row_data ->> %s))"
        " IS NULL) AS failed FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'attendance'",
        ("Date",),
    ).fetchone()
    elapsed = time.perf_counter() - started

    assert (row["rows"], row["failed"]) == (250_000, 125)
    assert elapsed < 2, f"took {elapsed:.2f} s"
