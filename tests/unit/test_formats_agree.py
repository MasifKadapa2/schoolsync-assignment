"""The rules and the SQL each list the date formats; these tests keep the two lists identical."""

from app.db.casting import DATE_FUNCTIONS, SWAPPED_FORMATS
from app.rules.model import AMBIGUOUS_DATE_FORMATS, DATE_FORMATS


def test_every_date_format_has_a_cast_function():
    assert set(DATE_FUNCTIONS) == set(DATE_FORMATS)


def test_the_ambiguous_formats_are_exactly_those_with_a_swapped_partner():
    assert set(SWAPPED_FORMATS) == set(AMBIGUOUS_DATE_FORMATS)
    assert all(SWAPPED_FORMATS[SWAPPED_FORMATS[f]] == f for f in SWAPPED_FORMATS)  # swapping twice is a no-op
