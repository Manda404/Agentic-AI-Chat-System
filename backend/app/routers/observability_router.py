"""Usage report without any question or document text. Administrators only outside local development, because it covers every user."""
from fastapi import APIRouter, Depends, HTTPException, Query

from app.config.settings import IS_LOCAL_ENV, settings
from app.dependencies.auth_dependencies import get_current_user
from app.dependencies.services import get_application_services
from app.models.auth_models import UserResponse
from app.service_container import ApplicationServices
from app.services.provider_budget import calls_today

router = APIRouter(prefix=settings.api_prefix, tags=["observability"])


@router.get("/observability")
def observability(
    hours: int = Query(default=24, ge=1, le=720),
    current_user: UserResponse = Depends(get_current_user),
    services: ApplicationServices = Depends(get_application_services),
) -> dict[str, object]:
    if not IS_LOCAL_ENV and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Observability requires an admin account.")
    return {**services.traces.report(hours), "calls_today": calls_today(), "daily_call_limit": settings.provider_daily_request_limit}
