from fastapi import APIRouter, Depends, Response

from app.config import get_settings
from app.db.session import database_health
from app.schemas.health import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])
settings = get_settings()


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "Dependency unavailable"}},
)
async def readiness(
    response: Response,
    database_ok: bool = Depends(database_health),
) -> ReadinessResponse:
    if not database_ok:
        response.status_code = 503
        return ReadinessResponse(status="unready", database="unavailable")
    return ReadinessResponse(status="ready", database="ok")
