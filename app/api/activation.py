"""(Bonus) POST /datasets/{dataset}/versions/{version}/activate and .../rollback."""

from fastapi import APIRouter, Request

from app.api.deps import DatasetDep, RepoDep
from app.api.schemas import ActivationOut
from app.services import activation

router = APIRouter(tags=["activation"])


@router.post("/datasets/{dataset}/versions/{version}/activate", response_model=ActivationOut)
def activate_version(dataset: DatasetDep, version: int, repo: RepoDep, request: Request) -> dict:
    return activation.activate(repo, dataset, version, request.app.state.workers.build_now)


@router.post("/datasets/{dataset}/versions/{version}/rollback", response_model=ActivationOut)
def rollback_version(dataset: DatasetDep, version: int, repo: RepoDep) -> dict:
    return activation.rollback(repo, dataset, version)
