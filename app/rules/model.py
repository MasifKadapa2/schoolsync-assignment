"""The table design: what each column means, its type, and whether it is empty-able or part of the ID.

A `Design` is what a suggestion proposes and what a version saves. Designs are compared after
normalising, so cosmetic differences (the AI's confidence, column order, how empty_values are
listed) never create a new version.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, get_args

Meaning = Literal[
    "student_id", "student_name", "class", "section", "date_of_birth", "admission_date", "house",
    "class_teacher", "room", "class_strength", "date", "attendance_status", "subject", "exam",
    "exam_date", "marks", "max_marks", "remarks", "other",
]  # fmt: skip
ColumnType = Literal["text", "integer", "decimal", "date", "boolean"]
DateFormat = Literal["DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY", "YYYY-MM-DD", "DD-Mon-YYYY"]

MEANINGS: tuple[str, ...] = get_args(Meaning)
COLUMN_TYPES: tuple[str, ...] = get_args(ColumnType)
DATE_FORMATS: tuple[str, ...] = get_args(DateFormat)
# Formats where swapping day and month can give another real date, so the data may not say
# which order is right. YYYY-MM-DD and DD-Mon-YYYY cannot be read the other way round.
AMBIGUOUS_DATE_FORMATS: tuple[str, ...] = ("DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY")

# Fields a person may change when approving; source_name identifies the column and never changes.
OVERRIDABLE_FIELDS = ("meaning", "type", "format", "can_be_empty", "part_of_id", "empty_values")


@dataclass(frozen=True)
class Column:
    source_name: str
    meaning: str
    type: str
    can_be_empty: bool
    part_of_id: bool
    format: str | None = None
    empty_values: tuple[str, ...] = ()

    def normalised(self) -> "Column":
        """Format only for dates; empty_values trimmed, without blanks or repeats, sorted."""
        values = {v.strip() for v in self.empty_values} - {""}
        return replace(
            self,
            format=self.format if self.type == "date" else None,
            empty_values=tuple(sorted(values)),
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "source_name": self.source_name,
            "meaning": self.meaning,
            "type": self.type,
            "can_be_empty": self.can_be_empty,
            "part_of_id": self.part_of_id,
            "empty_values": list(self.empty_values),
        }
        if self.format is not None:
            data["format"] = self.format
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Column":
        return cls(
            source_name=data["source_name"],
            meaning=data["meaning"],
            type=data["type"],
            can_be_empty=data["can_be_empty"],
            part_of_id=data["part_of_id"],
            format=data.get("format"),
            empty_values=tuple(data.get("empty_values") or ()),
        )


@dataclass(frozen=True)
class Design:
    columns: tuple[Column, ...]

    @classmethod
    def from_dicts(cls, columns: Iterable[Mapping[str, Any]]) -> "Design":
        return cls(tuple(Column.from_dict(c) for c in columns))

    def to_dicts(self) -> list[dict[str, Any]]:
        return [c.to_dict() for c in self.columns]

    def normalised(self) -> "Design":
        return Design(tuple(c.normalised() for c in self.columns))

    def by_name(self) -> dict[str, Column]:
        return {c.source_name: c for c in self.columns}

    @property
    def id_columns(self) -> tuple[Column, ...]:
        return tuple(c for c in self.columns if c.part_of_id)

    def design_hash(self) -> str:
        """Identifies the design regardless of column order. Saved with each version."""
        canonical = sorted((c.normalised().to_dict() for c in self.columns), key=lambda c: c["source_name"])
        payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()

    def with_overrides(self, overrides: Iterable[Mapping[str, Any]]) -> "Design":
        """Apply a person's changes, matched by source_name; only the fields given change."""
        by_name = self.by_name()
        changes: dict[str, dict[str, Any]] = {}
        for override in overrides:
            name = override["source_name"]
            if name not in by_name:
                raise ValueError(f"No column {name!r} in this suggestion; check the source_name.")
            if name in changes:
                raise ValueError(f"Column {name!r} is changed twice; send each column once.")
            fields = {k: v for k, v in override.items() if k in OVERRIDABLE_FIELDS}
            if "empty_values" in fields:
                fields["empty_values"] = tuple(fields["empty_values"])
            changes[name] = fields
        return Design(tuple(replace(c, **changes.get(c.source_name, {})) for c in self.columns))
