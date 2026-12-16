"""GET /datasets/{dataset}/rows and GET /datasets/{dataset}/rejected."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import DatasetDep, RepoDep
from app.api.schemas import RejectedPageOut, RowsPageOut
from app.services import reads

router = APIRouter(tags=["reads"])

Limit = Annotated[int, Query(ge=1, le=1000, description="items per page")]
Version = Annotated[int, Query(ge=1)]
OptionalVersion = Annotated[int | None, Query(ge=1, description="default: the active, else the highest built version")]
CursorParam = Annotated[str | None, Query(max_length=200, description="next_cursor from the previous page")]


@router.get("/datasets/{dataset}/rows", response_model=RowsPageOut)
def read_rows(
    dataset: DatasetDep, repo: RepoDep, version: OptionalVersion = None, limit: Limit = 100, cursor: CursorParam = None
) -> dict:
    return reads.read_rows(repo, dataset, version, limit, cursor)


@router.get("/datasets/{dataset}/rejected", response_model=RejectedPageOut)
def read_rejected(
    dataset: DatasetDep, version: Version, repo: RepoDep, limit: Limit = 100, cursor: CursorParam = None
) -> dict:
    return reads.read_rejected(repo, dataset, version, limit, cursor)
