"""What changed between the latest saved version and a new design, and whether a person must agree.

Columns are matched by source_name, after normalising (so confidence and order never count):

    first_version    there is no earlier version
    column_added     only new columns
    column_removed   only columns removed
    column_renamed   exactly one removed and one added, with the same meaning and type
    type_widened     the same columns; the only changes are integer -> decimal
    other            anything else, including any other change to a column's fields

A change needs a person (decision needs_review) when it is `other`, when it removes a column
that could not be empty, or when the set of ID columns changes. A renamed ID column is still the
same ID, and a renamed column is not "removed" (brief rule 10, openapi.yaml ChangeType).
"""

from dataclasses import dataclass, replace
from typing import Literal

from app.rules.model import Column, Design

ChangeType = Literal["first_version", "column_added", "column_removed", "column_renamed", "type_widened", "other"]


@dataclass(frozen=True)
class Change:
    kind: ChangeType | None  # None: the design is identical to the latest version
    needs_person: bool
    reasons: tuple[str, ...] = ()  # why a person is needed, for logs and messages

    @property
    def identical(self) -> bool:
        return self.kind is None


def is_widening(old: Column, new: Column) -> bool:
    """integer -> decimal with nothing else changed: every old value is still a valid new value."""
    return old.type == "integer" and new.type == "decimal" and replace(old, type="decimal") == new


def classify(old: Design | None, new: Design) -> Change:
    if old is None:
        return Change("first_version", needs_person=False)

    before, after = old.normalised().by_name(), new.normalised().by_name()
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    changed = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
    if not (added or removed or changed):
        return Change(None, needs_person=False)

    renamed: tuple[str, str] | None = None
    kind: ChangeType
    if changed:
        widened_only = all(is_widening(before[k], after[k]) for k in changed)
        kind = "type_widened" if widened_only and not (added or removed) else "other"
    elif added and not removed:
        kind = "column_added"
    elif removed and not added:
        kind = "column_removed"
    elif len(added) == len(removed) == 1 and (
        (before[removed[0]].meaning, before[removed[0]].type) == (after[added[0]].meaning, after[added[0]].type)
    ):
        kind, renamed = "column_renamed", (removed[0], added[0])
    else:
        kind = "other"

    reasons: list[str] = []
    if kind == "other":
        reasons.append("the change is not a simple addition, removal, rename or widening")

    really_removed = [name for name in removed if not (renamed and name == renamed[0])]
    for name in really_removed:
        if not before[name].can_be_empty:
            reasons.append(f"it removes column {name!r}, which could not be empty")

    old_ids = {name for name, column in before.items() if column.part_of_id}
    if renamed and renamed[0] in old_ids:
        old_ids = (old_ids - {renamed[0]}) | {renamed[1]}  # a renamed ID column is the same ID
    new_ids = {name for name, column in after.items() if column.part_of_id}
    if old_ids != new_ids:
        reasons.append(f"it changes the ID from {sorted(old_ids)} to {sorted(new_ids)}")

    return Change(kind, needs_person=bool(reasons), reasons=tuple(reasons))
