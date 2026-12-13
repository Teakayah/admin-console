"""Access approver endpoints for Portal access requests and Table Data API governance."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from src.auth import AuthenticatedUser, require_any_console_role, require_console_role
from src.correlation import get_request_correlation_id
from src.models import (
    AccessRequestDecision,
    ActionDispatchResult,
    DatasetPolicyPatchPayload,
    DatasetPolicyPayload,
    QuotaPayload,
    WorkloadPayload,
)
from src.routers.actions_common import _validate_segment
from src.services.dispatcher import dispatch_mutating_action, proxy_scoped_read, resolve_and_validate_target_env

router = APIRouter()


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


@router.put("/table-api/datasets/{dataset_id}", response_model=ActionDispatchResult)
async def patch_table_api_dataset(
    dataset_id: str,
    payload: DatasetPolicyPatchPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Partially update, approve, or revoke a Table Data API dataset policy."""
    safe_id = _validate_segment(dataset_id, "dataset_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        method="PUT",
        downstream_path=f"/api/v1/admin/datasets/{safe_id}",
        action_name="table_api.dataset_update",
        resource_label=f"table_api:dataset:{safe_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(exclude_none=True),
    )


@router.get("/dictionary/tables")
async def list_dictionary_catalog_tables(
    request: Request,
    env: Optional[str] = Query(default="development"),
    search: Optional[str] = Query(default=None, max_length=128),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """List Data Dictionary catalog tables and SELECT-level Entra ID principals."""
    cid = get_request_correlation_id(request)
    params = {"search": search} if search else None
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="dictionary_api",
        downstream_path="/api/v1/admin/catalog/tables",
        correlation_id=cid,
        params=params,
    )


@router.get("/dictionary/tables/{catalog}/{schema}/{table}/permissions")
async def get_dictionary_table_permissions(
    catalog: str,
    schema: str,
    table: str,
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Fetch table columns, PII hints, and SELECT-level Entra ID groups from Data Dictionary."""
    safe_cat = _validate_segment(catalog, "catalog")
    safe_sch = _validate_segment(schema, "schema")
    safe_tbl = _validate_segment(table, "table")
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="dictionary_api",
        downstream_path=f"/api/v1/admin/catalog/tables/{safe_cat}/{safe_sch}/{safe_tbl}/permissions",
        correlation_id=cid,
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
    scope: str = Query(default="default", min_length=1, max_length=128),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    """Fetch Table Data API concurrency and rate/row quotas for ``scope``."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
        service_key="table_data_api",
        downstream_path="/api/v1/admin/quotas",
        correlation_id=cid,
        params={"scope": scope},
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
    env_cfg = resolve_and_validate_target_env(
        env_param=env, header_target_env=None, user=user, required_role="operations_viewer",
    )
    fallback_docs = env_cfg.diagnostics_links.get("table_api_docs")
    try:
        data = await proxy_scoped_read(
            env_param=env,
            header_target_env=None,
            user=user,
            required_role="operations_viewer",
            service_key="table_data_api",
            downstream_path="/api/v1/developer/onboarding",
            correlation_id=cid,
        )
        if isinstance(data, dict):
            entra_auth = data.get("entra_auth") if isinstance(data.get("entra_auth"), dict) else {}
            swagger_path = str(data.get("swagger_ui_url") or "")
            resolved_docs = fallback_docs
            if swagger_path.startswith(("http://", "https://")):
                resolved_docs = swagger_path
            elif not resolved_docs and env_cfg and swagger_path.startswith("/"):
                resolved_docs = f"{env_cfg.table_data_api_url.rstrip('/')}{swagger_path}"
            data.setdefault("docs_url", resolved_docs)
            data.setdefault("delegated_scope", entra_auth.get("delegated_scope", "TableData.Read"))
            data.setdefault("workload_role", entra_auth.get("workload_app_role", "TableData.Workload.Read"))
            data["gateway_url"] = env_cfg.diagnostics_links.get("table_api_gateway")
            data["consumer_openapi_url"] = env_cfg.diagnostics_links.get("table_api_openapi")
        return data
    except HTTPException:
        return {
            "source": "fallback",
            "docs_url": fallback_docs,
            "openapi_url": f"{env_cfg.table_data_api_url}/openapi.json",
            "delegated_scope": "TableData.Read",
            "workload_role": "TableData.Workload.Read",
            "gateway_url": env_cfg.diagnostics_links.get("table_api_gateway"),
            "consumer_openapi_url": env_cfg.diagnostics_links.get("table_api_openapi"),
        }
