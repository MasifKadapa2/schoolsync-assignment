"""The suggestion checks: measurements in, check results and a decision out.

The database layer measures the raw rows (how many values are empty, fail to convert, repeat,
and which rows); these functions only judge the numbers. That split keeps every rule testable
in milliseconds, without a database.

The checks, their order and what they count follow openapi.yaml (CheckResult):

    per column, in the suggestion's column order:
      column_exists   every column             passes when the key is in at least one raw row
      type_cast       type is not text         passes when at most 0.1% of non-empty values fail
      leading_zeros   integer or decimal       passes when no value looks like 000123 or 07.5
      date_ambiguous  DD/MM, MM/DD formats     fails when every converted date also reads swapped
      not_empty       can_be_empty is false    passes when no value is empty
    then for the table:
      id_present      always                   passes when some column is part of the ID
      id_not_empty    if an ID exists          passes when no row has an empty ID column
      id_unique       if an ID exists          passes when no full ID repeats an earlier row
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from app.rules.model import AMBIGUOUS_DATE_FORMATS, Column, Design

Decision = Literal["approved", "needs_review", "rejected"]

# type_cast passes when failed / checked <= 1 / 1000 (0.1%, brief rule 1). Compared in whole
# numbers, failed * 1000 <= checked * 1, so there is no floating-point rounding at the edge.
MAX_CAST_FAILURES_PER_THOUSAND = 1

# Checks about the data: a person's approval cannot overrule these, only fix the design.
DATA_CHECKS = frozenset({"column_exists", "type_cast", "not_empty", "id_present", "id_not_empty", "id_unique"})
# Checks that need a person's judgement: approving the suggestion accepts them.
JUDGEMENT_CHECKS = frozenset({"leading_zeros", "date_ambiguous"})

SAMPLE_LIMIT = 10


@dataclass(frozen=True)
class SampleRow:
    source_file: str
    source_row: int


Samples = tuple[SampleRow, ...]


@dataclass(frozen=True)
class ColumnStats:
    """What the raw rows say about one suggested column."""

    present: bool  # the key appears in at least one raw row
    rows: int  # every raw row of the dataset
    empty: int  # missing, blank, or one of empty_values
    cast_failed: int = 0  # non-empty values that do not convert to the suggested type
    leading_zeros: int = 0  # non-empty values like 000123 or 07.5
    date_checked: int = 0  # values that convert with the suggested date format
    date_ambiguous: int = 0  # ...and also convert with day and month swapped
    samples: Mapping[str, Samples] = field(default_factory=dict)  # check name -> lowest failing rows

    @property
    def non_empty(self) -> int:
        return self.rows - self.empty


@dataclass(frozen=True)
class TableStats:
    """What the raw rows say about the ID columns together."""

    rows: int
    id_empty_rows: int = 0  # rows where any ID column is empty
    id_repeats: int = 0  # rows with a full ID that repeats an earlier row's
    samples: Mapping[str, Samples] = field(default_factory=dict)

    @property
    def id_full_rows(self) -> int:
        return self.rows - self.id_empty_rows


@dataclass(frozen=True)
class CheckResult:
    check: str
    column: str | None
    passed: bool
    checked: int
    failed: int
    sample_rows: Samples = ()

    @property
    def failure_rate(self) -> float:
        return self.failed / self.checked if self.checked else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "column": self.column,
            "passed": self.passed,
            "checked": self.checked,
            "failed": self.failed,
            "failure_rate": self.failure_rate,
            "sample_rows": [{"source_file": s.source_file, "source_row": s.source_row} for s in self.sample_rows],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CheckResult":
        return cls(
            check=data["check"],
            column=data["column"],
            passed=data["passed"],
            checked=data["checked"],
            failed=data["failed"],
            sample_rows=tuple(SampleRow(s["source_file"], s["source_row"]) for s in data["sample_rows"]),
        )


def _samples(stats: ColumnStats | TableStats, check: str) -> Samples:
    return tuple(stats.samples.get(check, ()))[:SAMPLE_LIMIT]


# --- which checks apply to a column ---------------------------------------------------------


def has_type_cast(column: Column) -> bool:
    return column.type != "text"


def has_leading_zeros(column: Column) -> bool:
    return column.type in ("integer", "decimal")


def has_date_ambiguous(column: Column) -> bool:
    return column.type == "date" and column.format in AMBIGUOUS_DATE_FORMATS


def has_not_empty(column: Column) -> bool:
    return not column.can_be_empty


# --- one function per check -----------------------------------------------------------------


def column_exists_check(column: Column, s: ColumnStats) -> CheckResult:
    return CheckResult("column_exists", column.source_name, s.present, checked=1, failed=0 if s.present else 1)


def type_cast_check(column: Column, s: ColumnStats) -> CheckResult:
    passed = s.cast_failed * 1000 <= s.non_empty * MAX_CAST_FAILURES_PER_THOUSAND
    return CheckResult("type_cast", column.source_name, passed, s.non_empty, s.cast_failed, _samples(s, "type_cast"))


def leading_zeros_check(column: Column, s: ColumnStats) -> CheckResult:
    return CheckResult(
        "leading_zeros",
        column.source_name,
        s.leading_zeros == 0,
        s.non_empty,
        s.leading_zeros,
        _samples(s, "leading_zeros"),
    )


def date_ambiguous_check(column: Column, s: ColumnStats) -> CheckResult:
    # Fails only when nothing in the data shows which order is right: every date that converts
    # would also be a real date with day and month swapped (e.g. every day is the 12th or earlier).
    passed = not (s.date_checked > 0 and s.date_ambiguous == s.date_checked)
    return CheckResult(
        "date_ambiguous",
        column.source_name,
        passed,
        s.date_checked,
        s.date_ambiguous,
        _samples(s, "date_ambiguous"),
    )


def not_empty_check(column: Column, s: ColumnStats) -> CheckResult:
    return CheckResult("not_empty", column.source_name, s.empty == 0, s.rows, s.empty, _samples(s, "not_empty"))


def id_present_check(design: Design) -> CheckResult:
    present = bool(design.id_columns)
    return CheckResult("id_present", None, present, checked=1, failed=0 if present else 1)


def id_not_empty_check(t: TableStats) -> CheckResult:
    return CheckResult("id_not_empty", None, t.id_empty_rows == 0, t.rows, t.id_empty_rows, _samples(t, "id_not_empty"))


def id_unique_check(t: TableStats) -> CheckResult:
    return CheckResult("id_unique", None, t.id_repeats == 0, t.id_full_rows, t.id_repeats, _samples(t, "id_unique"))


# --- all checks, and the decision -----------------------------------------------------------


def evaluate(design: Design, columns: Mapping[str, ColumnStats], table: TableStats) -> list[CheckResult]:
    """Every check that applies, in the order the contract fixes."""
    results: list[CheckResult] = []
    for column in design.columns:
        stats = columns[column.source_name]
        results.append(column_exists_check(column, stats))
        if has_type_cast(column):
            results.append(type_cast_check(column, stats))
        if has_leading_zeros(column):
            results.append(leading_zeros_check(column, stats))
        if has_date_ambiguous(column):
            results.append(date_ambiguous_check(column, stats))
        if has_not_empty(column):
            results.append(not_empty_check(column, stats))
    results.append(id_present_check(design))
    if design.id_columns:
        results.append(id_not_empty_check(table))
        results.append(id_unique_check(table))
    return results


def decide(checks: list[CheckResult], change_needs_person: bool = False) -> Decision:
    """rejected if a column is in no raw row; needs_review if anything else fails; else approved."""
    if any(c.check == "column_exists" and not c.passed for c in checks):
        return "rejected"
    if change_needs_person or any(not c.passed for c in checks):
        return "needs_review"
    return "approved"


def failed_data_checks(checks: list[CheckResult]) -> list[CheckResult]:
    """The failures an approval cannot accept (it accepts judgement checks)."""
    return [c for c in checks if c.check in DATA_CHECKS and not c.passed]
