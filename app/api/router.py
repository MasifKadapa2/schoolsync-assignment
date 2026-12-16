"""Every school-group route, under /v1/tenants/{tenant}, behind the tenant check."""

from fastapi import APIRouter, Depends

from app.api import builds, suggestions, versions
from app.api.deps import current_tenant

tenant_router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(current_tenant)])
tenant_router.include_router(suggestions.router)
tenant_router.include_router(versions.router)
tenant_router.include_router(builds.router)
