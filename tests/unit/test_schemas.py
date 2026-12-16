"""Request validation: everything that must become a 422 before any data is touched."""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.api.schemas import ApprovalIn, JoinCheckIn, SuggestionIn

ROOT = Path(__file__).resolve().parents[2]
SUGGESTION_FILES = sorted((ROOT / "suggestions").glob("term_*/*.json"))

VALID = {
    "tenant_id": "green_valley",
    "dataset": "exam_marks",
    "columns": [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "text", "can_be_empty": False,
         "part_of_id": True, "confidence": 0.95},
        {"source_name": "Marks", "meaning": "marks", "type": "integer", "can_be_empty": True,
         "part_of_id": False, "empty_values": ["AB"]},
        {"source_name": "Exam_Date", "meaning": "exam_date", "type": "date", "format": "DD/MM/YYYY",
         "can_be_empty": False, "part_of_id": False},
    ],
}  # fmt: skip


def with_change(change) -> dict:
    body = copy.deepcopy(VALID)
    change(body)
    return body


@pytest.mark.parametrize("path", SUGGESTION_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_given_ai_suggestion_is_well_formed(path):
    """Wrong suggestions are wrong about the data, not malformed: all 12 files must parse."""
    SuggestionIn.model_validate(json.loads(path.read_text()))


def test_a_valid_suggestion_becomes_a_design():
    design = SuggestionIn.model_validate(VALID).to_design()

    assert [c.source_name for c in design.columns] == ["Roll_No", "Marks", "Exam_Date"]
    assert design.by_name()["Marks"].empty_values == ("AB",)
    assert [c.source_name for c in design.id_columns] == ["Roll_No"]


@pytest.mark.parametrize(
    "case, change, message",
    [
        ("unknown type", lambda b: b["columns"][0].update(type="number"), "type"),
        ("unknown meaning", lambda b: b["columns"][0].update(meaning="roll_number"), "meaning"),
        ("missing field", lambda b: b["columns"][0].pop("part_of_id"), "part_of_id"),
        ("string for a boolean", lambda b: b["columns"][0].update(can_be_empty="yes"), "can_be_empty"),
        ("number for a string", lambda b: b["columns"][0].update(source_name=7), "source_name"),
        ("empty source_name", lambda b: b["columns"][0].update(source_name=""), "source_name"),
        ("source_name over 200", lambda b: b["columns"][0].update(source_name="x" * 201), "source_name"),
        ("confidence above 1", lambda b: b["columns"][0].update(confidence=1.5), "confidence"),
        ("no columns", lambda b: b.update(columns=[]), "columns"),
        ("dataset with spaces", lambda b: b.update(dataset="exam marks"), "dataset"),
        ("dataset starting with a digit", lambda b: b.update(dataset="1marks"), "dataset"),
        ("dataset over 63 characters", lambda b: b.update(dataset="m" * 64), "dataset"),
        ("hostile dataset", lambda b: b.update(dataset="marks; DROP TABLE raw_records"), "dataset"),
        ("date without format", lambda b: b["columns"][2].pop("format"), "has no format"),
        ("date with unknown format", lambda b: b["columns"][2].update(format="DD.MM.YYYY"), "DD.MM.YYYY"),
        ("same source_name twice", lambda b: b["columns"][1].update(source_name="Roll_No"), "more than once"),
        ("same meaning twice", lambda b: b["columns"][1].update(meaning="student_id"), "more than one column"),
        ("NUL in source_name", lambda b: b["columns"][0].update(source_name="Roll\x00No"), "NUL"),
        ("NUL in empty_values", lambda b: b["columns"][1].update(empty_values=["A\x00B"]), "NUL"),
        ("NUL in tenant_id", lambda b: b.update(tenant_id="green\x00valley"), "NUL"),
    ],
)
def test_invalid_suggestions_are_refused(case, change, message):
    with pytest.raises(ValidationError, match=message):
        SuggestionIn.model_validate(with_change(change))


def test_hostile_source_names_are_valid_requests():
    """A hostile name is legal input: safety comes from never putting it into SQL text (commit 8)."""
    body = with_change(lambda b: b["columns"][1].update(source_name="marks; DROP TABLE raw_records"))
    assert SuggestionIn.model_validate(body).columns[1].source_name == "marks; DROP TABLE raw_records"


def test_format_on_a_non_date_column_is_allowed_and_ignored_later():
    body = with_change(lambda b: b["columns"][1].update(format="DD/MM/YYYY"))
    design = SuggestionIn.model_validate(body).to_design()
    assert design.normalised().by_name()["Marks"].format is None


def test_approval_keeps_only_the_fields_a_person_sent():
    approval = ApprovalIn.model_validate(
        {"approved_by": "priya", "columns": [{"source_name": "Marks", "empty_values": ["AB"]}]}
    )
    assert approval.columns[0].changes() == {"source_name": "Marks", "empty_values": ["AB"]}


def test_approval_with_no_body_fields_is_valid():
    assert ApprovalIn.model_validate({}).columns == []


@pytest.mark.parametrize(
    "column",
    [
        {"source_name": "Marks", "type": None},  # null is not a change a person can make
        {"source_name": "Marks", "type": "number"},
        {"source_name": "Marks", "part_of_id": "true"},
        {"type": "text"},  # which column?
    ],
)
def test_invalid_overrides_are_refused(column):
    with pytest.raises(ValidationError):
        ApprovalIn.model_validate({"columns": [column]})


def test_join_columns_are_meanings():
    JoinCheckIn.model_validate({"left": {"dataset": "exam_marks", "column": "student_id"},
                                "right": {"dataset": "students", "column": "student_id", "version": 1}})  # fmt: skip
    with pytest.raises(ValidationError, match="column"):
        JoinCheckIn.model_validate({"left": {"dataset": "a", "column": "Roll_No"},
                                    "right": {"dataset": "b", "column": "student_id"}})  # fmt: skip
