"""Every check, passing and failing, plus ordering and the decision. No database needed."""

import pytest

from app.rules.checks import (
    CheckResult,
    ColumnStats,
    SampleRow,
    TableStats,
    date_ambiguous_check,
    decide,
    evaluate,
    failed_data_checks,
    leading_zeros_check,
    not_empty_check,
    type_cast_check,
)
from app.rules.model import Column, Design

ROLL = Column("Roll_No", "student_id", "text", can_be_empty=False, part_of_id=True)
MARKS = Column("Marks", "marks", "integer", can_be_empty=True, part_of_id=False)
SCORE = Column("Score", "marks", "decimal", can_be_empty=False, part_of_id=False)
DOB = Column("DOB", "date_of_birth", "date", can_be_empty=False, part_of_id=False, format="DD-MM-YYYY")
ISO = Column("Day", "date", "date", can_be_empty=False, part_of_id=False, format="YYYY-MM-DD")
PRESENT = Column("Present?", "attendance_status", "boolean", can_be_empty=False, part_of_id=False)

ROWS = [SampleRow("marks.xlsx", n) for n in range(1, 13)]


def stats(rows=1000, empty=0, **kw) -> ColumnStats:
    return ColumnStats(present=True, rows=rows, empty=empty, **kw)


def checks_of(results: list[CheckResult]) -> list[tuple[str, str | None]]:
    return [(r.check, r.column) for r in results]


# --- type_cast ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failed, non_empty, passes",
    [
        (0, 1000, True),
        (1, 1000, True),  # exactly 0.1%: passes
        (2, 1000, False),  # 0.2%: needs a person
        (1, 999, False),  # just over 0.1%
        (125, 250_000, True),  # Green Valley attendance dates: 0.05%
        (160, 20_000, False),  # Green Valley exam marks "AB": 0.8%
        (0, 0, True),  # every value empty: nothing can fail
    ],
)
def test_type_cast_threshold_is_one_in_a_thousand(failed, non_empty, passes):
    result = type_cast_check(MARKS, stats(rows=non_empty, cast_failed=failed))
    assert result.passed is passes
    assert (result.checked, result.failed) == (non_empty, failed)


def test_type_cast_counts_only_non_empty_values():
    result = type_cast_check(MARKS, stats(rows=1000, empty=200, cast_failed=1))
    assert result.checked == 800
    assert result.failure_rate == pytest.approx(1 / 800)


def test_a_passing_check_still_reports_the_values_that_failed():
    """Brief rule 6: always report the numbers, not just pass or fail."""
    result = type_cast_check(MARKS, stats(rows=250_000, cast_failed=125, samples={"type_cast": ROWS}))
    assert result.passed
    assert result.failed == 125
    assert result.sample_rows == tuple(ROWS[:10])  # at most 10, lowest first as measured


# --- leading_zeros, date_ambiguous, not_empty ----------------------------------------------


def test_leading_zeros_fail_on_any_value():
    assert leading_zeros_check(MARKS, stats(leading_zeros=0)).passed
    failing = leading_zeros_check(MARKS, stats(rows=2001, leading_zeros=2001))
    assert not failing.passed
    assert (failing.checked, failing.failed) == (2001, 2001)  # Green Valley Roll_No as an integer


@pytest.mark.parametrize(
    "converted, ambiguous, passes",
    [
        (8640, 8640, False),  # Sunrise exam dates: every day is the 12th or earlier
        (720, 284, True),  # Sunrise dates of birth: some days above 12 settle it
        (0, 0, True),  # nothing converted: nothing to judge (type_cast reports that)
    ],
)
def test_date_ambiguous_fails_only_when_every_date_reads_both_ways(converted, ambiguous, passes):
    result = date_ambiguous_check(DOB, stats(date_checked=converted, date_ambiguous=ambiguous))
    assert result.passed is passes
    assert (result.checked, result.failed) == (converted, ambiguous)


def test_not_empty_counts_every_row():
    result = not_empty_check(SCORE, stats(rows=8640, empty=95))
    assert not result.passed
    assert (result.checked, result.failed) == (8640, 95)  # Sunrise blank scores


# --- which checks run, and in what order ----------------------------------------------------


def test_checks_follow_column_order_then_table_checks():
    design = Design((ROLL, MARKS, DOB, ISO, PRESENT, SCORE))
    columns = {c.source_name: stats() for c in design.columns}

    assert checks_of(evaluate(design, columns, TableStats(rows=1000))) == [
        ("column_exists", "Roll_No"),
        ("not_empty", "Roll_No"),  # text: no type_cast
        ("column_exists", "Marks"),
        ("type_cast", "Marks"),
        ("leading_zeros", "Marks"),  # may be empty: no not_empty
        ("column_exists", "DOB"),
        ("type_cast", "DOB"),
        ("date_ambiguous", "DOB"),
        ("not_empty", "DOB"),
        ("column_exists", "Day"),
        ("type_cast", "Day"),  # YYYY-MM-DD cannot be ambiguous
        ("not_empty", "Day"),
        ("column_exists", "Present?"),
        ("type_cast", "Present?"),  # boolean: no leading_zeros
        ("not_empty", "Present?"),
        ("column_exists", "Score"),
        ("type_cast", "Score"),
        ("leading_zeros", "Score"),
        ("not_empty", "Score"),
        ("id_present", None),
        ("id_not_empty", None),
        ("id_unique", None),
    ]


def test_without_an_id_column_id_present_fails_and_the_other_id_checks_are_left_out():
    design = Design((MARKS,))
    results = evaluate(design, {"Marks": stats()}, TableStats(rows=1000))

    assert checks_of(results)[-1] == ("id_present", None)
    assert ("id_unique", None) not in checks_of(results)
    assert results[-1].passed is False and (results[-1].checked, results[-1].failed) == (1, 1)
    assert decide(results) == "needs_review"


def test_id_checks_count_empty_and_repeated_ids():
    design = Design((ROLL,))
    table = TableStats(rows=2001, id_empty_rows=3, id_repeats=1, samples={"id_unique": (SampleRow("s.xlsx", 418),)})
    by_check = {r.check: r for r in evaluate(design, {"Roll_No": stats(rows=2001)}, table)}

    assert (by_check["id_not_empty"].checked, by_check["id_not_empty"].failed) == (2001, 3)
    assert (by_check["id_unique"].checked, by_check["id_unique"].failed) == (1998, 1)  # full IDs only
    assert by_check["id_unique"].sample_rows == (SampleRow("s.xlsx", 418),)


def test_a_missing_column_fails_column_exists():
    missing = ColumnStats(present=False, rows=1000, empty=1000)
    results = evaluate(Design((ROLL,)), {"Roll_No": missing}, TableStats(rows=1000, id_empty_rows=1000))
    exists = results[0]
    assert (exists.check, exists.passed, exists.checked, exists.failed) == ("column_exists", False, 1, 1)


# --- the decision ---------------------------------------------------------------------------


def result(check: str, passed: bool) -> CheckResult:
    return CheckResult(check, "X", passed, checked=1, failed=0 if passed else 1)


@pytest.mark.parametrize(
    "results, needs_person, decision",
    [
        ([result("type_cast", True), result("id_unique", True)], False, "approved"),
        ([result("type_cast", True), result("id_unique", True)], True, "needs_review"),  # the change
        ([result("leading_zeros", False)], False, "needs_review"),  # judgement check
        ([result("id_unique", False)], False, "needs_review"),  # data check
        ([result("column_exists", False)], False, "rejected"),
        ([result("column_exists", False), result("type_cast", False)], True, "rejected"),  # rejected wins
    ],
)
def test_decision(results, needs_person, decision):
    assert decide(results, needs_person) == decision


def test_approval_may_accept_judgement_checks_but_not_data_checks():
    results = [result("leading_zeros", False), result("date_ambiguous", False), result("not_empty", False)]
    assert [c.check for c in failed_data_checks(results)] == ["not_empty"]


def test_results_serialise_to_the_contract_shape():
    r = type_cast_check(MARKS, stats(rows=20_000, cast_failed=160, samples={"type_cast": ROWS[:1]}))
    assert r.to_dict() == {
        "check": "type_cast",
        "column": "Marks",
        "passed": False,
        "checked": 20_000,
        "failed": 160,
        "failure_rate": 0.008,
        "sample_rows": [{"source_file": "marks.xlsx", "source_row": 1}],
    }
    assert CheckResult.from_dict(r.to_dict()) == r
