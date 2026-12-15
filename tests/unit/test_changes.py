"""Change classification: every change type, every reason a person is needed, and the real term 2 files."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.rules.changes import classify
from app.rules.model import Column, Design

ROOT = Path(__file__).resolve().parents[2]

CODE = Column("Code", "student_id", "text", can_be_empty=False, part_of_id=True)
MARKS = Column("Marks", "marks", "integer", can_be_empty=True, part_of_id=False)
HOUSE = Column("House", "house", "text", can_be_empty=True, part_of_id=False)
DOB = Column("DOB", "date_of_birth", "date", can_be_empty=False, part_of_id=False, format="DD-MM-YYYY")
REMARKS = Column("Remarks", "remarks", "text", can_be_empty=True, part_of_id=False)


def design(*columns: Column) -> Design:
    return Design(tuple(columns))


@pytest.mark.parametrize(
    "case, old, new, kind, needs_person",
    [
        ("first version", None, design(CODE), "first_version", False),
        ("identical", design(CODE, MARKS), design(CODE, MARKS), None, False),
        ("reordered", design(CODE, MARKS), design(MARKS, CODE), None, False),
        ("add a column that may be empty", design(CODE, MARKS), design(CODE, MARKS, HOUSE), "column_added", False),
        (
            "add a column that cannot be empty",  # allowed: not_empty checks the data
            design(CODE),
            design(CODE, replace(HOUSE, can_be_empty=False)),
            "column_added",
            False,
        ),
        ("add an ID column", design(CODE), design(CODE, replace(HOUSE, part_of_id=True)), "column_added", True),
        (
            "integer to decimal",
            design(CODE, MARKS),
            design(CODE, replace(MARKS, type="decimal")),
            "type_widened",
            False,
        ),
        ("decimal to integer", design(CODE, replace(MARKS, type="decimal")), design(CODE, MARKS), "other", True),
        (
            "widen and change another field",
            design(CODE, MARKS),
            design(CODE, replace(MARKS, type="decimal", can_be_empty=False)),
            "other",
            True,
        ),
        (
            "widen and add a column",
            design(CODE, MARKS),
            design(CODE, replace(MARKS, type="decimal"), HOUSE),
            "other",
            True,
        ),
        ("remove a column that could not be empty", design(CODE, DOB), design(CODE), "column_removed", True),
        ("remove a column that may be empty", design(CODE, REMARKS), design(CODE), "column_removed", False),
        ("remove an ID column", design(CODE, replace(MARKS, part_of_id=True)), design(CODE), "column_removed", True),
        (
            "rename the ID column",  # same meaning and type: still the same ID
            design(CODE, MARKS),
            design(replace(CODE, source_name="Student Code"), MARKS),
            "column_renamed",
            False,
        ),
        (
            "rename a column that could not be empty",  # renamed, not removed
            design(CODE, DOB),
            design(CODE, replace(DOB, source_name="Birth Date")),
            "column_renamed",
            False,
        ),
        (
            "rename with a different type",
            design(CODE, MARKS),
            design(CODE, replace(MARKS, source_name="Score", type="decimal")),
            "other",  # "other" always needs a person
            True,
        ),
        (
            "two removed, two added",
            design(CODE, MARKS, HOUSE),
            design(CODE, replace(MARKS, source_name="M"), replace(HOUSE, source_name="H")),
            "other",
            True,
        ),
        ("a column leaves the ID", design(CODE, replace(MARKS, part_of_id=True)), design(CODE, MARKS), "other", True),
        ("can_be_empty changes", design(CODE, MARKS), design(CODE, replace(MARKS, can_be_empty=False)), "other", True),
        ("empty_values change", design(CODE, MARKS), design(CODE, replace(MARKS, empty_values=("AB",))), "other", True),
    ],
)
def test_classify(case, old, new, kind, needs_person):
    change = classify(old, new)
    assert (change.kind, change.needs_person) == (kind, needs_person), change.reasons


def test_reasons_say_why_a_person_is_needed():
    change = classify(design(CODE, DOB), design(replace(CODE, part_of_id=False), replace(MARKS, part_of_id=True)))
    assert change.kind == "other"
    assert change.reasons == (
        "the change is not a simple addition, removal, rename or widening",
        "it removes column 'DOB', which could not be empty",
        "it changes the ID from ['Code'] to ['Marks']",
    )


def test_confidence_and_empty_value_spelling_are_not_changes():
    messy = replace(MARKS, empty_values=(" AB", "AB"))
    assert classify(design(CODE, replace(MARKS, empty_values=("AB",))), design(CODE, messy)).identical


# --- the real AI suggestions: what term 2 should produce ---------------------------------------

TERM1_FIXES = {  # the approvals a person makes for term 1 (tests/public/conftest.py)
    ("green_valley", "students"): [
        {"source_name": "Roll_No", "type": "text"},
        {"source_name": "Section", "part_of_id": True},
    ],
    ("green_valley", "exam_marks"): [
        {"source_name": "Marks", "empty_values": ["AB"]},
        {"source_name": "Subject", "part_of_id": True},
        {"source_name": "Exam", "part_of_id": True},
    ],
}


def suggestion(term: int, tenant: str, dataset: str) -> Design:
    data = json.loads((ROOT / "suggestions" / f"term_{term}" / f"{tenant}_{dataset}.json").read_text())
    return Design.from_dicts(data["columns"])


def version_1(tenant: str, dataset: str) -> Design:
    return suggestion(1, tenant, dataset).with_overrides(TERM1_FIXES.get((tenant, dataset), []))


@pytest.mark.parametrize(
    "tenant, dataset, kind, needs_person",
    [
        ("green_valley", "exam_marks", "type_widened", False),  # half marks: integer -> decimal
        ("green_valley", "students", "column_added", False),  # new House column
        ("sunrise", "students", "column_removed", True),  # DOB dropped, and it could not be empty
        ("sunrise", "attendance", "other", True),  # Att_Date leaves the ID
    ],
)
def test_term_2_suggestions_against_their_term_1_versions(tenant, dataset, kind, needs_person):
    change = classify(version_1(tenant, dataset), suggestion(2, tenant, dataset))
    assert (change.kind, change.needs_person) == (kind, needs_person), change.reasons
