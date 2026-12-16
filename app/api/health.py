"""Liveness check, outside the tenant routes: it needs no API key and touches no data."""

from fastapi import APIRouter

router = APIRouter(tags=["ops"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
