"""Scoped admin action, branding proxy, and access/API governance routes."""
from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, status

from src.auth import AuthenticatedUser, require_console_role
from src.correlation import get_request_correlation_id
from src.models import ActionDispatchResult
from src.routers import actions_branding, actions_governance, actions_table_api_ops, client_onboarding
from src.routers.actions_common import _SAFE_SEGMENT_RE, _validate_segment
from src.services.dispatcher import (
    dispatch_mutating_action,
    proxy_scoped_read,
    resolve_and_validate_target_env,
)
from src.store import get_store, sanitize_details

__all__ = [
    "_SAFE_SEGMENT_RE",
    "_validate_segment",
    "router",
]

router = APIRouter(prefix="/api/v1/console", tags=["console-actions"])
router.include_router(actions_branding.router)
router.include_router(actions_governance.router)
router.include_router(actions_table_api_ops.router)
router.include_router(client_onboarding.router)


# ---------------------------------------------------------------------------
# Service Operator & DLQ actions
# ---------------------------------------------------------------------------


@router.post("/actions/portal/pbi-sync", response_model=ActionDispatchResult)
async def trigger_portal_pbi_sync(
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("service_operator")),
):
    """Trigger Power BI workspace/dashboard sync on Portal."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="service_operator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/pbi-sync",
        action_name="portal.pbi_sync",
        resource_label="portal:pbi-sync",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.post("/actions/dictionary/sync", response_model=ActionDispatchResult)
async def trigger_dictionary_sync(
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    payload: Optional[dict[str, Any]] = Body(default=None),
    user: AuthenticatedUser = Depends(require_console_role("service_operator")),
):
    """Trigger metadata sync on Data Dictionary API."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="service_operator",
        service_key="dictionary_api",
        method="POST",
        downstream_path="/api/v1/admin/sync/trigger",
        action_name="dictionary.sync_trigger",
        resource_label="dictionary:sync",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload,
    )


@router.post("/actions/dictionary/sync/retry/{job_id}", response_model=ActionDispatchResult)
async def retry_dictionary_sync(
    job_id: str,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("service_operator")),
):
    """Retry a failed Dictionary sync job."""
    safe_job = _validate_segment(job_id, "job_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="service_operator",
        service_key="dictionary_api",
        method="POST",
        downstream_path=f"/api/v1/admin/sync/retry/{safe_job}",
        action_name="dictionary.sync_retry",
        resource_label=f"dictionary:sync:{safe_job}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.post("/actions/dictionary/groups-cache/flush", response_model=ActionDispatchResult)
async def flush_dictionary_groups_cache(
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("service_operator")),
):
    """Flush Entra groups/principal cache on Data Dictionary API."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="service_operator",
        service_key="dictionary_api",
        method="POST",
        downstream_path="/api/v1/admin/groups-cache/flush",
        action_name="dictionary.groups_cache_flush",
        resource_label="dictionary:groups-cache",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.get("/table-api/exports")
async def list_table_api_exports(
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """List export jobs from Table Data API for operator monitoring."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="operations_viewer",
        service_key="table_data_api",
        downstream_path="/api/v1/admin/exports",
        correlation_id=cid,
    )


@router.post("/actions/table-api/exports/{job_id}/cancel", response_model=ActionDispatchResult)
async def cancel_table_api_export(
    job_id: str,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("service_operator")),
):
    """Cancel an active or queued export job on Table Data API."""
    safe_job = _validate_segment(job_id, "job_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="service_operator",
        service_key="table_data_api",
        method="POST",
        downstream_path=f"/api/v1/admin/exports/{safe_job}/cancel",
        action_name="table_api.export_cancel",
        resource_label=f"table_api:export:{safe_job}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.get("/dlq")
async def list_dlq_entries(
    request: Request,
    env: str = Query(default="development"),
    limit: int = Query(default=100, ge=1, le=200),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """Inspect dead-lettered write-behind outbox items in ``stream:pending_sync:dlq``."""
    cid = get_request_correlation_id(request)
    env_cfg = resolve_and_validate_target_env(
        env_param=env,
        header_target_env=None,
        user=user,
        required_role="operations_viewer",
    )
    entries = get_store().inspect_dlq(environment=env_cfg.name, count=limit)
    sanitized = [
        {
            "dlq_id": e.get("dlq_id"),
            "op": e.get("op"),
            "table": e.get("table"),
            "pk_field": e.get("pk_field"),
            "pk_value": e.get("pk_value"),
            "attempts": e.get("attempts"),
            "error": e.get("error"),
            "failed_at": e.get("failed_at"),
            "correlation_id": e.get("correlation_id"),
        }
        for e in entries
    ]
    return {"environment": env_cfg.name, "correlation_id": cid, "entries": sanitized}


@router.post("/actions/dlq/{dlq_id}/retry", response_model=ActionDispatchResult)
async def retry_dlq_entry(
    dlq_id: str,
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("service_operator")),
):
    """Re-queue a dead-lettered outbox item back onto ``stream:pending_sync``."""
    _validate_segment(dlq_id.replace("-", "_"), "dlq_id")
    if not re.match(r"^[0-9]+-[0-9]+$", dlq_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid DLQ stream entry ID.",
        )
    cid = get_request_correlation_id(request)
    env_cfg = resolve_and_validate_target_env(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="service_operator",
    )
    store = get_store()
    ran = False

    def _run_dlq_retry() -> tuple[int, dict[str, Any]]:
        nonlocal ran
        ran = True
        requeued = store.retry_dlq_entry(dlq_id, environment=env_cfg.name)
        if requeued is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"DLQ entry '{dlq_id}' not found.",
            )
        store.record_audit_event(
            correlation_id=cid,
            environment=env_cfg.name,
            actor_email=user.email,
            actor_role=user.primary_role,
            action="outbox.dlq_retry",
            resource=f"dlq:{dlq_id}",
            outcome="success",
            details=sanitize_details({"table": requeued["table"], "pk_value": requeued["pk_value"]}),
        )
        res = ActionDispatchResult(
            correlation_id=cid,
            environment=env_cfg.name,
            service="admin-console",
            action="outbox.dlq_retry",
            outcome="success",
            status_code=200,
            idempotent_replay=False,
            downstream_result=requeued,
        )
        return 200, res.model_dump()

    outcome = store.idempotency.execute(
        _run_dlq_retry,
        actor=user.oid,
        action=f"dlq.retry:{env_cfg.name}",
        idempotency_key=idempotency_key,
        payload={"dlq_id": dlq_id},
    )
    return ActionDispatchResult(**{**outcome["body"], "idempotent_replay": not ran, "correlation_id": cid})
