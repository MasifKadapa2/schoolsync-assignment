"""Cast functions: the one definition of how a raw string becomes a typed value.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15

Suggestion checks and builds both call these functions, so a check that counts 125 bad dates
and a build that rejects 125 rows can never disagree.

Each function returns NULL when the value does not convert; it never raises, because one error
would abort a whole INSERT ... SELECT. Each is a single SQL expression marked IMMUTABLE, which
lets PostgreSQL inline it into the calling query instead of calling a function per row: on
250,000 rows that is the difference between about 27 seconds and under half a second.

Patterns use [0-9], never \\d: in some locales \\d also matches non-Latin digits such as Arabic-Indic.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UPGRADE = r"""
-- Values are trimmed of surrounding whitespace before anything else, including the
-- non-breaking space that spreadsheets often leave behind.
CREATE FUNCTION ss.trim_ws(v text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT btrim(v, E' \t\n\r\f\013 ')
$$;

-- Empty: missing from the row (NULL), blank after trimming, or one of the column's
-- empty_values (which the service trims before passing them in). Expects a trimmed value.
CREATE FUNCTION ss.is_empty(v text, empty_values text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT v IS NULL OR v = '' OR v = ANY (empty_values)
$$;

-- A real calendar date, or NULL. Checks the ranges first, so make_date never raises.
CREATE FUNCTION ss.make_date_or_null(y integer, m integer, d integer) RETURNS date
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN y >= 1 AND m BETWEEN 1 AND 12 AND d >= 1 AND d <= CASE
            WHEN m = 2 THEN CASE WHEN (y % 4 = 0 AND y % 100 <> 0) OR y % 400 = 0 THEN 29 ELSE 28 END
            WHEN m IN (4, 6, 9, 11) THEN 30
            ELSE 31
        END
        THEN make_date(y, m, d)
    END
$$;

-- integer: optional sign, then digits. Up to 18 digits, so every accepted value fits a bigint.
CREATE FUNCTION ss.cast_integer(v text) RETURNS bigint
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN v ~ '^[+-]?[0-9]{1,18}$' THEN v::bigint END
$$;

-- decimal: optional sign, digits with an optional fraction (78.5, .5, 100). At most 1,000
-- characters, well inside what numeric can hold, so the cast itself can never raise.
CREATE FUNCTION ss.cast_decimal(v text) RETURNS numeric
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN length(v) <= 1000 AND v ~ '^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)$' THEN v::numeric
    END
$$;

-- boolean: y, yes, true, t, 1 / n, no, false, f, 0, in any letter case.
CREATE FUNCTION ss.cast_boolean(v text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN lower(v) IN ('y', 'yes', 'true', 't', '1') THEN true
        WHEN lower(v) IN ('n', 'no', 'false', 'f', '0') THEN false
    END
$$;

-- Dates: the value must match the format exactly (two-digit day and month) and be a real date.
CREATE FUNCTION ss.cast_date_dmy_slash(v text) RETURNS date     -- DD/MM/YYYY
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN v ~ '^[0-9]{2}/[0-9]{2}/[0-9]{4}$' THEN ss.make_date_or_null(
        substr(v, 7, 4)::integer, substr(v, 4, 2)::integer, substr(v, 1, 2)::integer) END
$$;

CREATE FUNCTION ss.cast_date_mdy_slash(v text) RETURNS date     -- MM/DD/YYYY
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN v ~ '^[0-9]{2}/[0-9]{2}/[0-9]{4}$' THEN ss.make_date_or_null(
        substr(v, 7, 4)::integer, substr(v, 1, 2)::integer, substr(v, 4, 2)::integer) END
$$;

CREATE FUNCTION ss.cast_date_dmy_dash(v text) RETURNS date      -- DD-MM-YYYY
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN v ~ '^[0-9]{2}-[0-9]{2}-[0-9]{4}$' THEN ss.make_date_or_null(
        substr(v, 7, 4)::integer, substr(v, 4, 2)::integer, substr(v, 1, 2)::integer) END
$$;

CREATE FUNCTION ss.cast_date_mdy_dash(v text) RETURNS date      -- MM-DD-YYYY
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN v ~ '^[0-9]{2}-[0-9]{2}-[0-9]{4}$' THEN ss.make_date_or_null(
        substr(v, 7, 4)::integer, substr(v, 1, 2)::integer, substr(v, 4, 2)::integer) END
$$;

CREATE FUNCTION ss.cast_date_ymd_dash(v text) RETURNS date      -- YYYY-MM-DD
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN v ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN ss.make_date_or_null(
        substr(v, 1, 4)::integer, substr(v, 6, 2)::integer, substr(v, 9, 2)::integer) END
$$;

-- DD-Mon-YYYY, such as 05-Jul-2026. The month must be written exactly: Jul, not JUL or jul.
CREATE FUNCTION ss.cast_date_dmon_dash(v text) RETURNS date     -- DD-Mon-YYYY
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN v ~ '^[0-9]{2}-(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-[0-9]{4}$'
        THEN ss.make_date_or_null(
            substr(v, 8, 4)::integer,
            array_position(ARRAY['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                                 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'], substr(v, 4, 3)),
            substr(v, 1, 2)::integer)
    END
$$;
"""

DOWNGRADE = """
DROP FUNCTION ss.cast_date_dmon_dash(text);
DROP FUNCTION ss.cast_date_ymd_dash(text);
DROP FUNCTION ss.cast_date_mdy_dash(text);
DROP FUNCTION ss.cast_date_dmy_dash(text);
DROP FUNCTION ss.cast_date_mdy_slash(text);
DROP FUNCTION ss.cast_date_dmy_slash(text);
DROP FUNCTION ss.cast_boolean(text);
DROP FUNCTION ss.cast_decimal(text);
DROP FUNCTION ss.cast_integer(text);
DROP FUNCTION ss.make_date_or_null(integer, integer, integer);
DROP FUNCTION ss.is_empty(text, text[]);
DROP FUNCTION ss.trim_ws(text);
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
