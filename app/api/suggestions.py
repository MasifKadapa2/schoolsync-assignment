"""POST /suggestions, GET /suggestions/{suggestion_id} and POST /suggestions/{suggestion_id}/approve."""

from fastapi import APIRouter, status

from app.api.deps import RepoDep
from app.api.schemas import ApprovalIn, SuggestionIn, SuggestionResultOut
from app.services import suggestions

router = APIRouter(tags=["suggestions"])


@router.post("/suggestions", status_code=status.HTTP_201_CREATED, response_model=SuggestionResultOut)
def create_suggestion(body: SuggestionIn, repo: RepoDep) -> dict:
    submitted = body.model_dump(mode="json", exclude_unset=True)
    return suggestions.create_suggestion(repo, submitted, body.to_design())


@router.get("/suggestions/{suggestion_id}", response_model=SuggestionResultOut)
def get_suggestion(suggestion_id: str, repo: RepoDep) -> dict:
    return suggestions.get_suggestion(repo, suggestion_id)


@router.post("/suggestions/{suggestion_id}/approve", response_model=SuggestionResultOut)
def approve_suggestion(suggestion_id: str, body: ApprovalIn, repo: RepoDep) -> dict:
    overrides = [column.changes() for column in body.columns]
    return suggestions.approve_suggestion(repo, suggestion_id, overrides, body.approved_by)
