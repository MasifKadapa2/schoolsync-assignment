"""POST /datasets/{dataset}/builds and GET /jobs/{job_id}."""

from fastapi import APIRouter, Request, status

from app.api.deps import DatasetDep, RepoDep
from app.api.schemas import BuildAcceptedOut, BuildIn, JobOut
from app.services import builds

router = APIRouter(tags=["builds"])


@router.post("/datasets/{dataset}/builds", status_code=status.HTTP_202_ACCEPTED, response_model=BuildAcceptedOut)
def start_build(dataset: DatasetDep, body: BuildIn, repo: RepoDep, request: Request) -> dict:
    return builds.start_build(repo, dataset, body.version, request.app.state.workers.wake)


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, repo: RepoDep) -> dict:
    return builds.get_job(repo, job_id)
