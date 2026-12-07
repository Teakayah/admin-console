"""Overview, environment registry, and unified audit trail routes."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from src.auth import AuthenticatedUser, require_console_role
from src.config import load_environments_registry
from src.correlation import get_request_correlation_id
from src.models import AuditQueryResponse, EnvironmentSummary, OverviewResponse, ServiceStatusPanel
from src.services.aggregator import fetch_overview, fetch_table_api_status, fetch_unified_audit, table_notification_follows

router = APIRouter(prefix="/api/v1/console", tags=["console-overview"])


class NotificationFollowRequest(BaseModel):
    following: bool


class NotificationFollowResponse(BaseModel):
    following: bool
    browser_scope: str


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


@router.get("/table-api/status", response_model=ServiceStatusPanel)
async def get_table_api_status(
    request: Request,
    env: str = Query(default="development", min_length=1, max_length=64),
    trend_minutes: Literal["15", "60"] | None = None,
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """Check only the Table Data API, without polling the other platform services."""
    return await fetch_table_api_status(
        env_name=env, user=user, correlation_id=get_request_correlation_id(request), trend_minutes=trend_minutes,
    )


@router.get("/table-api/follow", response_model=NotificationFollowResponse)
def get_table_api_follow(
    env: str = Query(default="development", min_length=1, max_length=64),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    follows = table_notification_follows(env, user)
    return NotificationFollowResponse(following=follows.followed_since() is not None, browser_scope=follows.browser_scope)


@router.put("/table-api/follow", response_model=NotificationFollowResponse)
def set_table_api_follow(
    body: NotificationFollowRequest,
    env: str = Query(default="development", min_length=1, max_length=64),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    follows = table_notification_follows(env, user)
    follows.set_following(body.following, now=datetime.now(timezone.utc))
    return NotificationFollowResponse(following=follows.followed_since() is not None, browser_scope=follows.browser_scope)


@router.get("/audit", response_model=AuditQueryResponse)
async def get_unified_audit(
    request: Request,
    env: str = Query(default="development", min_length=1, max_length=64),
    correlation_id: Optional[str] = Query(default=None, max_length=128),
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
