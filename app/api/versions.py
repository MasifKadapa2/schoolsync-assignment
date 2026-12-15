"""GET /datasets/{dataset}/versions and GET /datasets/{dataset}/versions/{version}."""

from fastapi import APIRouter

from app.api.deps import RepoDep
from app.api.schemas import VersionDetailOut, VersionsOut
from app.services import versions

router = APIRouter(tags=["versions"])


@router.get("/datasets/{dataset}/versions", response_model=VersionsOut)
def list_versions(dataset: str, repo: RepoDep) -> dict:
    return versions.list_versions(repo, dataset)


@router.get("/datasets/{dataset}/versions/{version}", response_model=VersionDetailOut)
def get_version(dataset: str, version: int, repo: RepoDep) -> dict:
    return versions.get_version(repo, dataset, version)
