"""Turns a column's type and format into SQL that calls the right cast function.

The functions themselves live in the database (migration 0002). This module only chooses
among them, from fixed dictionaries: a type or format from a request is looked up here, never
pasted into SQL, so an unexpected value raises instead of reaching the database.
"""

from psycopg import sql

# Column type -> PostgreSQL type of the clean-table column.
SQL_TYPES: dict[str, str] = {
    "text": "text",
    "integer": "bigint",
    "decimal": "numeric",
    "date": "date",
    "boolean": "boolean",
}

# Column type -> cast function (dates are chosen by format instead).
_TYPE_FUNCTIONS: dict[str, str] = {
    "integer": "cast_integer",
    "decimal": "cast_decimal",
    "boolean": "cast_boolean",
}

# Date format -> cast function.
DATE_FUNCTIONS: dict[str, str] = {
    "DD/MM/YYYY": "cast_date_dmy_slash",
    "MM/DD/YYYY": "cast_date_mdy_slash",
    "DD-MM-YYYY": "cast_date_dmy_dash",
    "MM-DD-YYYY": "cast_date_mdy_dash",
    "YYYY-MM-DD": "cast_date_ymd_dash",
    "DD-Mon-YYYY": "cast_date_dmon_dash",
}

# The same format with day and month swapped, for the date_ambiguous check. Formats where a
# swap is impossible (YYYY-MM-DD, DD-Mon-YYYY) are not ambiguous and are absent.
SWAPPED_FORMATS: dict[str, str] = {
    "DD/MM/YYYY": "MM/DD/YYYY",
    "MM/DD/YYYY": "DD/MM/YYYY",
    "DD-MM-YYYY": "MM-DD-YYYY",
    "MM-DD-YYYY": "DD-MM-YYYY",
}


def cast_expression(
    value: sql.Composable, column_type: str, date_format: str | None = None
) -> sql.Composable:
    """SQL that converts `value` (an already trimmed text expression) to `column_type`.

    The result is NULL when the value does not convert. Text needs no conversion.
    """
    if column_type == "text":
        return value
    if column_type == "date":
        if date_format not in DATE_FUNCTIONS:
            raise ValueError(f"unknown date format {date_format!r}")
        function = DATE_FUNCTIONS[date_format]
    elif column_type in _TYPE_FUNCTIONS:
        function = _TYPE_FUNCTIONS[column_type]
    else:
        raise ValueError(f"unknown column type {column_type!r}")
    return sql.SQL("ss.{}({})").format(sql.Identifier(function), value)


def swapped_format(date_format: str) -> str | None:
    """The day-month-swapped format, or None when the format cannot be ambiguous."""
    return SWAPPED_FORMATS.get(date_format)


def sql_type(column_type: str) -> sql.SQL:
    """The clean-table column type for a column type."""
    if column_type not in SQL_TYPES:
        raise ValueError(f"unknown column type {column_type!r}")
    return sql.SQL(SQL_TYPES[column_type])
