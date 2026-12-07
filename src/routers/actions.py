"""Scoped admin action, branding proxy, and access/API governance routes."""
from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile, status
from platform_ui.tokens import MAX_LOGO_BYTES, validate_logo_bytes

from src.auth import AuthenticatedUser, require_console_role
from src.config import get_environment_config
from src.correlation import get_request_correlation_id
from src.models import (
    AccessRequestDecision,
    ActionDispatchResult,
    BrandPreviewRequest,
    DatasetPolicyPayload,
    QuotaPayload,
    WorkloadPayload,
)
from src.services.dispatcher import (
    dispatch_mutating_action,
    fetch_active_brand_profile,
    proxy_scoped_read,
    resolve_and_validate_target_env,
)
from src.store import get_store, sanitize_details

router = APIRouter(prefix="/api/v1/console", tags=["console-actions"])

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _validate_segment(value: str, label: str) -> str:
    if not _SAFE_SEGMENT_RE.match(value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} identifier.",
        )
    return value


# ---------------------------------------------------------------------------
# Service Operator actions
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


# ---------------------------------------------------------------------------
# Brand Administrator endpoints (plus public active brand token consumer)
# ---------------------------------------------------------------------------


@router.get("/brand/active")
async def get_active_brand(
    request: Request,
    env: str = Query(default="development", min_length=1, max_length=64),
):
    """Fetch active company branding tokens from Portal (with editorial default fallback)."""
    cid = get_request_correlation_id(request)
    return await fetch_active_brand_profile(env_name=env, correlation_id=cid)


@router.get("/brand/profiles")
async def list_brand_profiles(
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """List versioned brand profiles from Portal."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        downstream_path="/api/v1/admin/brand/profiles",
        correlation_id=cid,
    )


@router.post("/brand/preview", response_model=ActionDispatchResult)
async def preview_brand_profile(
    payload: BrandPreviewRequest,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Validate and preview brand tokens & WCAG AA contrast via Portal."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/preview",
        action_name="brand.preview",
        resource_label=f"portal:brand:preview:{payload.company_name}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(),
    )


@router.post("/brand/publish", response_model=ActionDispatchResult)
async def publish_brand_profile(
    payload: BrandPreviewRequest,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Publish a new active company brand profile via Portal."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/publish",
        action_name="brand.publish",
        resource_label=f"portal:brand:publish:{payload.company_name}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(),
    )


@router.post("/brand/restore/{version}", response_model=ActionDispatchResult)
async def restore_brand_profile(
    version: int,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Restore a previous brand profile version via Portal."""
    if version < 1:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid version.")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path=f"/api/v1/admin/brand/restore/{version}",
        action_name="brand.restore",
        resource_label=f"portal:brand:v{version}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.post("/brand/reset", response_model=ActionDispatchResult)
async def reset_brand_profile(
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Reset active brand profile to editorial defaults via Portal."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/reset",
        action_name="brand.reset",
        resource_label="portal:brand:default",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.post("/brand/logo", response_model=ActionDispatchResult)
async def upload_brand_logo(
    request: Request,
    file: UploadFile = File(...),
    alt_en: str = Form(...),
    alt_fr: str = Form(...),
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Forward a validated company logo to the target environment's brand store."""
    raw_bytes = await file.read(MAX_LOGO_BYTES + 1)
    if len(raw_bytes) > MAX_LOGO_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Logo exceeds the 256 KB limit.")
    try:
        mime = validate_logo_bytes(raw_bytes, alt_en=alt_en, alt_fr=alt_fr)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/logo",
        action_name="brand.logo_upload",
        resource_label="portal:brand:logo",
        correlation_id=get_request_correlation_id(request),
        idempotency_key=idempotency_key,
        payload={"alt_en": alt_en.strip(), "alt_fr": alt_fr.strip()},
        files={"file": ("logo", raw_bytes, mime)},
    )


# ---------------------------------------------------------------------------
# Access Approver endpoints (Portal access requests + Table Data API governance)
# ---------------------------------------------------------------------------


@router.get("/access-requests")
async def list_access_requests(
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """List Portal workspace/dashboard access requests."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="portal",
        downstream_path="/api/v1/admin/access-requests",
        correlation_id=cid,
    )


@router.put("/access-requests/{request_id}", response_model=ActionDispatchResult)
async def decide_access_request(
    request_id: str,
    payload: AccessRequestDecision,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Approve or deny a Portal access request."""
    safe_id = _validate_segment(request_id, "request_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="portal",
        method="PUT",
        downstream_path=f"/api/v1/admin/access-requests/{safe_id}",
        action_name="access_request.decide",
        resource_label=f"portal:access-request:{safe_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(exclude_none=True),
    )


@router.get("/table-api/datasets")
async def list_table_api_datasets(
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """List Table Data API dataset policies."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        downstream_path="/api/v1/admin/datasets",
        correlation_id=cid,
    )


@router.post("/table-api/datasets", response_model=ActionDispatchResult)
async def create_table_api_dataset(
    payload: DatasetPolicyPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Create or approve a Table Data API dataset policy."""
    cid = get_request_correlation_id(request)
    full_name = f"{payload.catalog}.{payload.schema_name}.{payload.table}"
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="POST",
        downstream_path="/api/v1/admin/datasets",
        action_name="table_api.dataset_upsert",
        resource_label=f"table_api:dataset:{full_name}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(by_alias=True),
    )


@router.put("/table-api/datasets", response_model=ActionDispatchResult)
async def update_table_api_dataset(
    payload: DatasetPolicyPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Update a Table Data API dataset policy."""
    cid = get_request_correlation_id(request)
    full_name = f"{payload.catalog}.{payload.schema_name}.{payload.table}"
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="PUT",
        downstream_path="/api/v1/admin/datasets",
        action_name="table_api.dataset_update",
        resource_label=f"table_api:dataset:{full_name}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(by_alias=True),
    )


@router.get("/table-api/workloads")
async def list_table_api_workloads(
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """List Table Data API managed workload registrations."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        downstream_path="/api/v1/admin/workloads",
        correlation_id=cid,
    )


@router.post("/table-api/workloads", response_model=ActionDispatchResult)
async def create_table_api_workload(
    payload: WorkloadPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Register a managed workload in Table Data API."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="POST",
        downstream_path="/api/v1/admin/workloads",
        action_name="table_api.workload_create",
        resource_label=f"table_api:workload:{payload.entra_app_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(exclude_none=True),
    )


@router.put("/table-api/workloads", response_model=ActionDispatchResult)
async def update_table_api_workload(
    payload: WorkloadPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Update a managed workload in Table Data API."""
    cid = get_request_correlation_id(request)
    target = payload.workload_id or payload.entra_app_id
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="PUT",
        downstream_path="/api/v1/admin/workloads",
        action_name="table_api.workload_update",
        resource_label=f"table_api:workload:{target}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(exclude_none=True),
    )


@router.put("/table-api/workloads/{workload_id}", response_model=ActionDispatchResult)
async def update_table_api_workload_by_id(
    workload_id: str,
    payload: WorkloadPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Update a specific managed workload by ID in Table Data API."""
    safe_id = _validate_segment(workload_id, "workload_id")
    cid = get_request_correlation_id(request)
    body = payload.model_dump(exclude_none=True)
    body["workload_id"] = safe_id
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="PUT",
        downstream_path=f"/api/v1/admin/workloads/{safe_id}",
        action_name="table_api.workload_update",
        resource_label=f"table_api:workload:{safe_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=body,
    )


@router.delete("/table-api/workloads/{workload_id}", response_model=ActionDispatchResult)
async def revoke_table_api_workload(
    workload_id: str,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Revoke/delete a managed workload registration in Table Data API."""
    safe_id = _validate_segment(workload_id, "workload_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="DELETE",
        downstream_path=f"/api/v1/admin/workloads/{safe_id}",
        action_name="table_api.workload_delete",
        resource_label=f"table_api:workload:{safe_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.get("/table-api/quotas")
async def get_table_api_quotas(
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Fetch Table Data API concurrency and rate/row quotas."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        downstream_path="/api/v1/admin/quotas",
        correlation_id=cid,
    )


@router.put("/table-api/quotas", response_model=ActionDispatchResult)
async def update_table_api_quotas(
    payload: QuotaPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Update Table Data API concurrency and row/byte quotas."""
    cid = get_request_correlation_id(request)
    body = payload.model_dump(exclude_none=True)
    extra = body.pop("extra", {})
    body.update(extra)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="PUT",
        downstream_path="/api/v1/admin/quotas",
        action_name="table_api.quotas_update",
        resource_label="table_api:quotas",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=body,
    )


@router.get("/table-api/onboarding")
async def get_table_api_onboarding(
    request: Request,
    env: str = Query(default="development"),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """Fetch Table Data API developer onboarding links and examples (with safe fallback)."""
    cid = get_request_correlation_id(request)
    env_cfg = get_environment_config(env)
    try:
        return await proxy_scoped_read(
            env_param=env,
            header_target_env=None,
            user=user,
            required_role="operations_viewer",
            service_key="table_data_api",
            downstream_path="/api/v1/developer/onboarding",
            correlation_id=cid,
        )
    except HTTPException:
        docs_url = (
            env_cfg.diagnostics_links.get("table_api_docs")
            if env_cfg
            else "http://localhost:8090/docs"
        )
        return {
            "source": "fallback",
            "docs_url": docs_url,
            "openapi_url": f"{env_cfg.table_data_api_url}/openapi.json" if env_cfg else None,
            "delegated_scope": "TableData.Read",
            "workload_role": "TableData.Workload.Read",
        }


# ---------------------------------------------------------------------------
# Write-Behind Outbox Dead-Letter Queue (DLQ) inspection & retry
# ---------------------------------------------------------------------------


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
    safe_id = _validate_segment(dlq_id.replace("-", "_"), "dlq_id")
    del safe_id  # validated format; Redis stream IDs use `<ms>-<seq>`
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
