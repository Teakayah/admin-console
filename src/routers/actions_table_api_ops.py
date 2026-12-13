"""Table Data API cache, preflight, Entra permission sync, and bounded Try Query routes."""
from __future__ import annotations

import time
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status

from src.auth import AuthenticatedUser, require_any_console_role, require_console_role
from src.config import get_downstream_action_timeout
from src.correlation import get_request_correlation_id
from src.http_client import get_async_client
from src.models import (
    ActionDispatchResult,
    CacheRefreshPayload,
    DatasetPreflightPayload,
    DatasetTryQueryPayload,
    DatasetWarmPayload,
    SyncPermissionsPayload,
)
from src.platform_auth import downstream_bearer
from src.routers.actions_common import _validate_segment
from src.services.dispatcher import dispatch_mutating_action, proxy_scoped_read, resolve_and_validate_target_env
from src.store import get_store

router = APIRouter()


@router.post("/table-api/cache/refresh", response_model=ActionDispatchResult)
async def refresh_table_api_cache(
    payload: CacheRefreshPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_any_console_role("service_operator", "access_approver")),
):
    """Trigger Blue/Green daily cache refresh & pre-warming in Table Data API."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role=("service_operator", "access_approver"),
        service_key="table_data_api",
        method="POST",
        downstream_path="/api/v1/admin/cache/refresh",
        action_name="table_api.cache_refresh",
        resource_label="table_api:cache:refresh",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(exclude_none=True),
    )


@router.post("/table-api/datasets/{dataset_id}/cache/warm", response_model=ActionDispatchResult)
async def warm_table_api_dataset_cache(
    dataset_id: str,
    payload: DatasetWarmPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_any_console_role("service_operator", "access_approver")),
):
    """Pre-warm a dataset into staging epoch and flip atomically."""
    safe_id = _validate_segment(dataset_id, "dataset_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role=("service_operator", "access_approver"),
        service_key="table_data_api",
        method="POST",
        downstream_path=f"/api/v1/admin/datasets/{safe_id}/cache/warm",
        action_name="table_api.cache_warm",
        resource_label=f"table_api:dataset:{safe_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(exclude_none=True),
    )


@router.post("/table-api/datasets/{dataset_id}/cache/invalidate", response_model=ActionDispatchResult)
async def invalidate_table_api_dataset_cache(
    dataset_id: str,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_any_console_role("service_operator", "access_approver")),
):
    """Invalidate all cached entries for a dataset in O(1) via epoch bump."""
    safe_id = _validate_segment(dataset_id, "dataset_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role=("service_operator", "access_approver"),
        service_key="table_data_api",
        method="POST",
        downstream_path=f"/api/v1/admin/datasets/{safe_id}/cache/invalidate",
        action_name="table_api.cache_invalidate",
        resource_label=f"table_api:dataset:{safe_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )


@router.get("/table-api/datasets/{dataset_id}/cache/hot-queries")
async def list_table_api_dataset_hot_queries(
    dataset_id: str,
    request: Request,
    env: Optional[str] = Query(default="development"),
    limit: int = Query(default=10, ge=1, le=30),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("operations_viewer")),
):
    """Fetch top normalized hot query shapes observed for a dataset."""
    safe_id = _validate_segment(dataset_id, "dataset_id")
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="operations_viewer",
        service_key="table_data_api",
        downstream_path=f"/api/v1/admin/datasets/{safe_id}/cache/hot-queries",
        correlation_id=cid,
        params={"limit": limit},
    )


@router.post("/table-api/datasets/sync-permissions", response_model=ActionDispatchResult)
async def sync_table_api_dataset_permissions(
    payload: SyncPermissionsPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_any_console_role("service_operator", "access_approver")),
):
    """Synchronize dataset Entra ID SELECT permissions from Data Dictionary and invalidate changed caches."""
    cid = get_request_correlation_id(request)
    body_payload = payload.model_dump(exclude_none=True)
    if user.auth_mode == "mock" and payload.permissions_by_dataset is None:
        datasets = await proxy_scoped_read(
            env_param=env,
            header_target_env=x_target_environment,
            user=user,
            required_role=("service_operator", "access_approver"),
            service_key="table_data_api",
            downstream_path="/api/v1/admin/datasets",
            correlation_id=cid,
        )
        target_set = set(payload.dataset_ids) if payload.dataset_ids is not None else None
        resolved_map: dict[str, list[str]] = {}
        for ds in datasets if isinstance(datasets, list) else []:
            ds_id = str(
                ds.get("dataset_id")
                or f"{ds.get('catalog_name') or ds.get('catalog', '')}.{ds.get('schema_name') or ds.get('schema', '')}.{ds.get('table_name') or ds.get('table', '')}"
            )
            if target_set is not None and ds_id not in target_set:
                continue
            parts = ds_id.split(".")
            if len(parts) != 3:
                continue
            cat = _validate_segment(parts[0], "catalog")
            sch = _validate_segment(parts[1], "schema")
            tbl = _validate_segment(parts[2], "table")
            try:
                perms = await proxy_scoped_read(
                    env_param=env,
                    header_target_env=x_target_environment,
                    user=user,
                    required_role=("service_operator", "access_approver"),
                    service_key="dictionary_api",
                    downstream_path=f"/api/v1/admin/catalog/tables/{cat}/{sch}/{tbl}/permissions",
                    correlation_id=cid,
                )
            except HTTPException:
                continue
            if isinstance(perms, dict):
                resolved_map[ds_id] = [str(p) for p in (perms.get("select_principals") or [])]
        body_payload["permissions_by_dataset"] = resolved_map

    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role=("service_operator", "access_approver"),
        service_key="table_data_api",
        method="POST",
        downstream_path="/api/v1/admin/datasets/sync-permissions",
        action_name="table_api.sync_permissions",
        resource_label="table_api:datasets:sync-permissions",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=body_payload,
    )


@router.post("/table-api/datasets/{dataset_id}/preflight", response_model=ActionDispatchResult)
async def preflight_table_api_dataset(
    dataset_id: str,
    payload: DatasetPreflightPayload,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_any_console_role("service_operator", "access_approver")),
):
    """Run readiness preflight checks on a dataset policy via Table Data API."""
    safe_id = _validate_segment(dataset_id, "dataset_id")
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role=("service_operator", "access_approver"),
        service_key="table_data_api",
        method="POST",
        downstream_path=f"/api/v1/admin/datasets/{safe_id}/preflight",
        action_name="table_api.dataset_preflight",
        resource_label=f"table_api:dataset:{safe_id}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(exclude_none=True),
    )


@router.post("/table-api/datasets/{dataset_id}/try-query")
async def try_query_table_api_dataset(
    dataset_id: str,
    payload: DatasetTryQueryPayload,
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
) -> dict[str, Any]:
    """Execute a bounded LIMIT 5 sample query against Table Data API admin endpoint for steward verification."""
    safe_id = _validate_segment(dataset_id, "dataset_id")
    parts = safe_id.split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="dataset_id must be in <catalog>.<schema>.<table> format.",
        )
    for seg_name, seg_val in zip(("catalog", "schema", "table"), parts):
        _validate_segment(seg_val, seg_name)

    cid = get_request_correlation_id(request)
    env_cfg = resolve_and_validate_target_env(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="access_approver",
    )
    query_body = payload.model_dump(exclude_none=True)
    query_body["page_size"] = min(5, max(1, int(payload.page_size)))

    headers: dict[str, str] = {"X-Correlation-ID": cid, "X-Target-Environment": env_cfg.name}
    token = await downstream_bearer(user, env_cfg, "table_data_api")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    store = get_store()
    resource_label = f"table_api:dataset:{safe_id}"
    start_ts = time.monotonic()
    try:
        async with get_async_client(
            base_url=env_cfg.service_url("table_data_api"),
            timeout=get_downstream_action_timeout(),
        ) as client:
            resp = await client.post(
                f"/api/v1/admin/datasets/{safe_id}/try-query",
                json=query_body,
                headers=headers,
            )
    except httpx.HTTPError as exc:
        store.record_audit_event(
            correlation_id=cid,
            environment=env_cfg.name,
            actor_email=user.email,
            actor_role=user.primary_role,
            action="table_api.dataset_try_query",
            resource=resource_label,
            outcome="unavailable",
            details={"downstream_service": "table_data_api", "error": type(exc).__name__},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Downstream service 'table_data_api' is unreachable.",
        ) from exc

    latency_ms = int((time.monotonic() - start_ts) * 1000)
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except Exception:
            detail = resp.text[:250] or f"HTTP {resp.status_code}"
        outcome = "denied" if resp.status_code in (401, 403) else "error"
        store.record_audit_event(
            correlation_id=cid,
            environment=env_cfg.name,
            actor_email=user.email,
            actor_role=user.primary_role,
            action="table_api.dataset_try_query",
            resource=resource_label,
            outcome=outcome,
            details={"downstream_service": "table_data_api", "status_code": resp.status_code, "latency_ms": latency_ms},
        )
        raise HTTPException(status_code=resp.status_code, detail=detail)

    data = resp.json() if resp.content else {}
    if not isinstance(data, dict):
        data = {"rows": []}
    store.record_audit_event(
        correlation_id=cid,
        environment=env_cfg.name,
        actor_email=user.email,
        actor_role=user.primary_role,
        action="table_api.dataset_try_query",
        resource=resource_label,
        outcome="success",
        details={
            "downstream_service": "table_data_api",
            "page_size": query_body["page_size"],
            "row_count": len(data.get("rows") or []),
            "latency_ms": latency_ms,
        },
    )
    return {
        **data,
        "x_cache": resp.headers.get("X-Cache", "BYPASS"),
        "etag": resp.headers.get("ETag", ""),
        "x_data_freshness": resp.headers.get("X-Data-Freshness", ""),
        "latency_ms": latency_ms,
    }
