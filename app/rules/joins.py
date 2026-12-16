"""Whether joining two clean tables on one column is safe: a pure function of measured counts.

Only values decide, never column names (brief rule 15). The danger case is a left row that finds
more than one right row: every total over the joined rows counts that row twice. So a join that
can double count is never safe, whatever its match rate (brief rule 16).
"""

from dataclasses import asdict, dataclass
from typing import Any, Literal

JoinKind = Literal["one_to_one", "many_to_one", "one_to_many", "many_to_many"]

MIN_MATCH_RATE = 0.95

# (left_unique, right_unique) -> kind
KINDS: dict[tuple[bool, bool], JoinKind] = {
    (True, True): "one_to_one",
    (False, True): "many_to_one",
    (True, False): "one_to_many",
    (False, False): "many_to_many",
}


@dataclass(frozen=True)
class JoinSide:
    dataset: str
    column: str  # a meaning
    version: int | None = None  # None: the same default as GET rows


@dataclass(frozen=True)
class JoinStats:
    """What one SQL pass measures over the two clean tables."""

    left_rows: int
    right_rows: int
    left_unique: bool  # no non-empty value repeats on the left
    right_unique: bool
    left_non_empty: int  # left rows with a value (empty values never match)
    left_matched: int  # of those, rows that find at least one right row
    double_counts: bool  # some left row finds more than one right row


@dataclass(frozen=True)
class JoinResult:
    left_rows: int
    right_rows: int
    left_unique: bool
    right_unique: bool
    match_rate: float
    kind: JoinKind
    double_counts: bool
    decision: Literal["safe", "unsafe"]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def judge(stats: JoinStats) -> JoinResult:
    match_rate = stats.left_matched / stats.left_non_empty if stats.left_non_empty else 0.0
    safe = not stats.double_counts and match_rate >= MIN_MATCH_RATE
    return JoinResult(
        left_rows=stats.left_rows,
        right_rows=stats.right_rows,
        left_unique=stats.left_unique,
        right_unique=stats.right_unique,
        match_rate=match_rate,
        kind=KINDS[(stats.left_unique, stats.right_unique)],
        double_counts=stats.double_counts,
        decision="safe" if safe else "unsafe",
    )
