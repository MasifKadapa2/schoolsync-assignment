"""Request and response bodies, mirroring openapi.yaml exactly.

Request models are strict: "can_be_empty": "yes" is a 422, not quietly read as true, because a
wrongly typed field in a suggestion is exactly the kind of quiet error this service exists to stop.
"""

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.rules.model import Column, ColumnType, Design, Meaning
from app.rules.validation import design_problems

DATASET_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"


def _no_nul(value: str) -> str:
    # PostgreSQL text and jsonb cannot store the NUL character; refuse it here as a 422
    # instead of letting it fail inside the database as a 500.
    if "\x00" in value:
        raise ValueError("must not contain the NUL character (\\u0000)")
    return value


SafeStr = Annotated[str, AfterValidator(_no_nul)]


class _Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


# --- requests -------------------------------------------------------------------------------


class ColumnIn(_Request):
    source_name: SafeStr = Field(min_length=1, max_length=200, description="key in raw row_data")
    meaning: Meaning
    type: ColumnType
    format: SafeStr | None = Field(None, max_length=50, description="required for type date")
    can_be_empty: bool
    part_of_id: bool
    empty_values: list[Annotated[SafeStr, Field(max_length=200)]] = Field(default_factory=list, max_length=100)
    confidence: float | None = Field(None, ge=0, le=1)

    def to_column(self) -> Column:
        return Column(
            source_name=self.source_name,
            meaning=self.meaning,
            type=self.type,
            can_be_empty=self.can_be_empty,
            part_of_id=self.part_of_id,
            format=self.format,
            empty_values=tuple(self.empty_values),
        )


class SuggestionIn(_Request):
    tenant_id: SafeStr | None = Field(None, max_length=200)
    dataset: str = Field(pattern=DATASET_PATTERN)
    columns: list[ColumnIn] = Field(min_length=1, max_length=500)

    def to_design(self) -> Design:
        return Design(tuple(c.to_column() for c in self.columns))

    @model_validator(mode="after")
    def _whole_design_rules(self) -> "SuggestionIn":
        problems = design_problems(self.to_design())
        if problems:
            raise ValueError(" ".join(problems))
        return self


class ColumnOverrideIn(_Request):
    """A person's change to one column. Only the fields sent change; null is never a valid change."""

    source_name: SafeStr = Field(min_length=1, max_length=200)
    meaning: Meaning = None
    type: ColumnType = None
    format: SafeStr | None = Field(None, max_length=50)
    can_be_empty: bool = None
    part_of_id: bool = None
    empty_values: list[Annotated[SafeStr, Field(max_length=200)]] = Field(None, max_length=100)

    def changes(self) -> dict[str, Any]:
        """The fields this person actually sent (source_name included)."""
        return self.model_dump(exclude_unset=True)


class ApprovalIn(_Request):
    approved_by: SafeStr | None = Field(None, max_length=200)
    columns: list[ColumnOverrideIn] = Field(default_factory=list, max_length=500)


class BuildIn(_Request):
    version: int = Field(ge=1)


class JoinSideIn(_Request):
    dataset: SafeStr = Field(min_length=1, max_length=200)
    column: Meaning
    version: int | None = Field(None, ge=1)


class JoinCheckIn(_Request):
    left: JoinSideIn
    right: JoinSideIn


# --- responses ------------------------------------------------------------------------------

CheckName = Literal[
    "column_exists", "type_cast", "leading_zeros", "date_ambiguous", "not_empty",
    "id_present", "id_not_empty", "id_unique",
]  # fmt: skip
ChangeType = Literal["first_version", "column_added", "column_removed", "column_renamed", "type_widened", "other"]
Decision = Literal["approved", "needs_review", "rejected"]


class SampleRow(BaseModel):
    source_file: str
    source_row: int


class CheckResultOut(BaseModel):
    check: CheckName
    column: str | None
    passed: bool
    checked: int
    failed: int
    failure_rate: float
    sample_rows: list[SampleRow]


class SuggestionResultOut(BaseModel):
    suggestion_id: str
    dataset: str
    decision: Decision
    version: int | None
    change_type: ChangeType | None
    checks: list[CheckResultOut]


class ColumnOut(BaseModel):
    source_name: str
    meaning: Meaning
    type: ColumnType
    format: str | None = None
    can_be_empty: bool
    part_of_id: bool
    empty_values: list[str] = []


class VersionSummaryOut(BaseModel):
    version: int
    change_type: ChangeType
    created_at: str


class VersionsOut(BaseModel):
    dataset: str
    versions: list[VersionSummaryOut]


class VersionDetailOut(BaseModel):
    dataset: str
    version: int
    change_type: ChangeType
    columns: list[ColumnOut]
    created_at: str


class BuildAcceptedOut(BaseModel):
    job_id: str


class JobOut(BaseModel):
    job_id: str
    dataset: str
    version: int
    status: Literal["queued", "running", "succeeded", "failed"]
    rows_received: int | None
    rows_loaded: int | None
    rows_rejected: int | None
    error: str | None


class RowsPageOut(BaseModel):
    dataset: str
    version: int
    rows: list[dict[str, Any]]
    next_cursor: str | None


class RejectedItemOut(BaseModel):
    source_file: str
    source_row: int
    column: str | None
    value: str | None
    reason: Literal["cannot_convert", "empty_not_allowed", "duplicate_id"]


class RejectedPageOut(BaseModel):
    dataset: str
    version: int
    items: list[RejectedItemOut]
    next_cursor: str | None


class JoinCheckOut(BaseModel):
    left_rows: int
    right_rows: int
    left_unique: bool
    right_unique: bool
    match_rate: float
    kind: Literal["one_to_one", "many_to_one", "one_to_many", "many_to_many"]
    double_counts: bool
    decision: Literal["safe", "unsafe"]


class ActivationOut(BaseModel):
    dataset: str
    active_version: int
