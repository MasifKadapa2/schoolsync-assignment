"""Designs: normalising, identity (the hash), approval overrides and whole-design rules."""

from dataclasses import replace

import pytest

from app.rules.model import Column, Design
from app.rules.validation import design_problems

ROLL = Column("Roll_No", "student_id", "text", can_be_empty=False, part_of_id=True)
MARKS = Column("Marks", "marks", "integer", can_be_empty=True, part_of_id=False, empty_values=("AB",))
DATE = Column("Exam_Date", "exam_date", "date", can_be_empty=False, part_of_id=False, format="DD/MM/YYYY")
DESIGN = Design((ROLL, MARKS, DATE))


def test_normalising_cleans_empty_values_and_drops_format_from_non_dates():
    messy = Column("Marks", "marks", "integer", True, False, format="DD/MM/YYYY", empty_values=(" AB", "-", "AB", ""))
    clean = messy.normalised()
    assert clean.empty_values == ("-", "AB")
    assert clean.format is None
    assert DATE.normalised().format == "DD/MM/YYYY"


def test_the_hash_ignores_column_order_and_cosmetic_differences():
    reordered = Design((DATE, MARKS, ROLL))
    messy_marks = replace(MARKS, empty_values=("AB ", "AB"))
    assert reordered.design_hash() == DESIGN.design_hash()
    assert Design((ROLL, messy_marks, DATE)).design_hash() == DESIGN.design_hash()


@pytest.mark.parametrize(
    "changed",
    [
        replace(MARKS, type="decimal"),
        replace(MARKS, can_be_empty=False),
        replace(MARKS, part_of_id=True),
        replace(MARKS, meaning="max_marks"),
        replace(MARKS, empty_values=()),
    ],
)
def test_the_hash_changes_when_the_design_does(changed):
    assert Design((ROLL, changed, DATE)).design_hash() != DESIGN.design_hash()


def test_the_hash_is_stable_across_releases():
    """Saved versions store this hash; changing how it is computed would break 'same design twice'."""
    assert DESIGN.design_hash() == "04e443b36917207de694f005bf4536639ea7a29598bd229ba8a1777f8a8f892b"


def test_a_design_survives_a_round_trip_through_json():
    assert Design.from_dicts(DESIGN.to_dicts()) == DESIGN


def test_overrides_change_only_the_fields_given():
    approved = DESIGN.with_overrides(
        [{"source_name": "Marks", "type": "decimal"}, {"source_name": "Roll_No", "part_of_id": False}]
    )
    marks, roll = approved.by_name()["Marks"], approved.by_name()["Roll_No"]
    assert marks == replace(MARKS, type="decimal")  # empty_values ("AB",) untouched
    assert roll == replace(ROLL, part_of_id=False)
    assert approved.by_name()["Exam_Date"] == DATE
    assert [c.source_name for c in approved.columns] == ["Roll_No", "Marks", "Exam_Date"]


@pytest.mark.parametrize(
    "overrides, message",
    [
        ([{"source_name": "Score", "type": "text"}], "No column 'Score'"),
        ([{"source_name": "Marks", "type": "text"}, {"source_name": "Marks", "can_be_empty": False}], "twice"),
    ],
)
def test_bad_overrides_are_refused(overrides, message):
    with pytest.raises(ValueError, match=message):
        DESIGN.with_overrides(overrides)


def test_a_valid_design_has_no_problems():
    assert design_problems(DESIGN) == []


def test_an_override_can_break_a_rule_and_validation_catches_it():
    """Turning Marks into a date without a format must be refused after the merge, too."""
    broken = DESIGN.with_overrides([{"source_name": "Marks", "type": "date"}])
    assert design_problems(broken) == [
        "Column 'Marks' is a date but has no format; use one of "
        "DD/MM/YYYY, MM/DD/YYYY, DD-MM-YYYY, MM-DD-YYYY, YYYY-MM-DD, DD-Mon-YYYY."
    ]


def test_every_problem_is_reported_not_just_the_first():
    design = Design((ROLL, replace(ROLL, meaning="other"), replace(MARKS, meaning="student_id")))
    problems = design_problems(design)
    assert len(problems) == 2
    assert "'Roll_No' appears more than once" in problems[0]
    assert "'student_id' is used by more than one column" in problems[1]
