"""POST /suggestions and GET /suggestions/{suggestion_id}."""

from fastapi import APIRouter, status

from app.api.deps import RepoDep
from app.api.schemas import SuggestionIn, SuggestionResultOut
from app.services import suggestions

router = APIRouter(tags=["suggestions"])


@router.post("/suggestions", status_code=status.HTTP_201_CREATED, response_model=SuggestionResultOut)
def create_suggestion(body: SuggestionIn, repo: RepoDep) -> dict:
    submitted = body.model_dump(mode="json", exclude_unset=True)
    return suggestions.create_suggestion(repo, submitted, body.to_design())


@router.get("/suggestions/{suggestion_id}", response_model=SuggestionResultOut)
def get_suggestion(suggestion_id: str, repo: RepoDep) -> dict:
    return suggestions.get_suggestion(repo, suggestion_id)
