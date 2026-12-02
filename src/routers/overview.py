"""Overview, environment registry, and unified audit trail routes."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from src.auth import AuthenticatedUser, require_console_role
from src.config import load_environments_registry
from src.correlation import get_request_correlation_id
from src.models import AuditQueryResponse, EnvironmentSummary, OverviewResponse
from src.services.aggregator import fetch_overview, fetch_unified_audit

router = APIRouter(prefix="/api/v1/console", tags=["console-overview"])


@router.get("/environments", response_model=list[EnvironmentSummary])
async def list_environments(
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """List configured target environments and caller's effective roles per environment."""
    registry = load_environments_registry()
    summaries: list[EnvironmentSummary] = []
    for env_name, cfg in registry.items():
        scoped_roles = cfg.roles_allowed_for(user.groups)
        caller_roles = user.effective_roles_for_environment(scoped_roles)
        summaries.append(
            EnvironmentSummary(
                name=env_name,
                label_en=cfg.label_en,
                label_fr=cfg.label_fr,
                allowed_roles=list(cfg.allowed_roles),
                caller_roles=caller_roles,
                can_view=user.can_perform_in_environment("operations_viewer", scoped_roles),
                can_operate=user.can_perform_in_environment("service_operator", scoped_roles),
                can_admin_brand=user.can_perform_in_environment(
                    "brand_administrator", scoped_roles
                ),
                can_approve_access=user.can_perform_in_environment(
                    "access_approver", scoped_roles
                ),
                diagnostics_links=cfg.diagnostics_links,
            )
        )
    return summaries


@router.get("/overview", response_model=OverviewResponse)
async def get_overview(
    request: Request,
    env: str = Query(default="development", min_length=1, max_length=64),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """Aggregate health status panels across Portal, Dictionary API, and Table Data API."""
    cid = get_request_correlation_id(request)
    return await fetch_overview(env_name=env, user=user, correlation_id=cid)


@router.get("/audit", response_model=AuditQueryResponse)
async def get_unified_audit(
    request: Request,
    env: str = Query(default="development", min_length=1, max_length=64),
    correlation_id: Optional[str] = Query(default=None, max_length=64),
    service: Optional[str] = Query(default=None, max_length=64),
    actor: Optional[str] = Query(default=None, max_length=128),
    action: Optional[str] = Query(default=None, max_length=128),
    outcome: Optional[str] = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=200),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """Aggregate and filter audit events across all services plus console dispatch log."""
    cid = get_request_correlation_id(request)
    return await fetch_unified_audit(
        env_name=env,
        user=user,
        correlation_id=cid,
        filter_correlation_id=correlation_id,
        service=service,
        actor=actor,
        action=action,
        outcome=outcome,
        limit=limit,
    )
