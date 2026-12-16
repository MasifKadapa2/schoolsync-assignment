"""POST /joins/check."""

from fastapi import APIRouter

from app.api.deps import RepoDep
from app.api.schemas import JoinCheckIn, JoinCheckOut
from app.rules.joins import JoinSide
from app.services import joins

router = APIRouter(tags=["joins"])


@router.post("/joins/check", response_model=JoinCheckOut)
def check_join(body: JoinCheckIn, repo: RepoDep) -> dict:
    left, right = (JoinSide(s.dataset, s.column, s.version) for s in (body.left, body.right))
    return joins.check_join(repo, left, right)
