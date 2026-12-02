"""Auditable admin action dispatcher with role/environment guards and idempotency caching."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

import httpx
from fastapi import HTTPException, status

from src.auth import AuthenticatedUser
from src.config import (
    DEFAULT_BRAND_PROFILE,
    EnvironmentConfig,
    get_downstream_action_timeout,
    get_downstream_status_timeout,
    get_environment_config,
)
from src.http_client import get_async_client
from src.models import ActionDispatchResult, ConsoleRole
from src.platform_auth import downstream_bearer
from src.store import get_store, sanitize_details


def resolve_and_validate_target_env(
    *,
    env_param: Optional[str],
    header_target_env: Optional[str],
    user: AuthenticatedUser,
    required_role: ConsoleRole,
) -> EnvironmentConfig:
    """Validate ``env`` vs ``X-Target-Environment`` (409) and caller role/env scope (403)."""
    norm_param = (env_param or "").strip().lower() or None
    norm_header = (header_target_env or "").strip().lower() or None

    if norm_param and norm_header and norm_param != norm_header:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Target environment mismatch: query/body '{norm_param}' != "
                f"X-Target-Environment '{norm_header}'."
            ),
        )

    target_env = norm_param or norm_header or "development"
    env_cfg = get_environment_config(target_env)
    if env_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Unknown or unconfigured target environment '{target_env}'.",
        )

    if not user.has_role(required_role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role '{required_role}' is required for this action.",
        )

    if not user.can_perform_in_environment(required_role, env_cfg.roles_allowed_for(user.groups)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role is not authorized to perform '{required_role}' actions in '{target_env}'.",
        )
    return env_cfg


def _hash_request(method: str, path: str, payload: Any) -> str:
    canonical = json.dumps(
        {"method": method, "path": path, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _safe_error_detail(resp: httpx.Response) -> Any:
    try:
        body = resp.json()
        if isinstance(body, dict) and "detail" in body:
            return body["detail"]
        return body
    except Exception:
        return resp.text[:300] or f"HTTP {resp.status_code}"


async def dispatch_mutating_action(
    *,
    env_param: Optional[str],
    header_target_env: Optional[str],
    user: AuthenticatedUser,
    required_role: ConsoleRole,
    service_key: str,
    method: str,
    downstream_path: str,
    action_name: str,
    resource_label: str,
    correlation_id: str,
    idempotency_key: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
) -> ActionDispatchResult:
    """Validate role + env scope, enforce idempotency, dispatch downstream, and record audit."""
    env_cfg = resolve_and_validate_target_env(
        env_param=env_param,
        header_target_env=header_target_env,
        user=user,
        required_role=required_role,
    )
    store = get_store()
    req_hash = _hash_request(method, downstream_path, payload or {})

    if idempotency_key:
        cached = store.get_idempotency_record(
            idempotency_key=idempotency_key,
            actor_oid=user.oid,
            action=action_name,
            target_env=env_cfg.name,
        )
        if cached is not None:
            if cached["request_hash"] != req_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency-Key reused with different request parameters.",
                )
            cached_resp = dict(cached["response"])
            cached_resp["idempotent_replay"] = True
            cached_resp["correlation_id"] = correlation_id
            return ActionDispatchResult(**cached_resp)

    base_url = env_cfg.service_url(service_key)
    headers: dict[str, str] = {
        "X-Correlation-ID": correlation_id,
        "X-Target-Environment": env_cfg.name,
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    token = await downstream_bearer(user, env_cfg, service_key)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    timeout = get_downstream_action_timeout()
    try:
        async with get_async_client(base_url=base_url, timeout=timeout) as client:
            resp = await client.request(
                method=method.upper(),
                url=downstream_path,
                json=payload if payload is not None else None,
                headers=headers,
            )
    except httpx.HTTPError as exc:
        store.record_audit_event(
            correlation_id=correlation_id,
            environment=env_cfg.name,
            actor_email=user.email,
            actor_role=user.primary_role,
            action=action_name,
            resource=resource_label,
            outcome="unavailable",
            details={"downstream_service": service_key, "error": type(exc).__name__},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Downstream service '{service_key}' is unreachable.",
        ) from exc

    if resp.status_code >= 400:
        detail = _safe_error_detail(resp)
        outcome = (
            "conflict"
            if resp.status_code == 409
            else "denied"
            if resp.status_code in (401, 403)
            else "error"
        )
        store.record_audit_event(
            correlation_id=correlation_id,
            environment=env_cfg.name,
            actor_email=user.email,
            actor_role=user.primary_role,
            action=action_name,
            resource=resource_label,
            outcome=outcome,
            details={
                "downstream_service": service_key,
                "status_code": resp.status_code,
            },
        )
        raise HTTPException(status_code=resp.status_code, detail=detail)

    try:
        downstream_data = resp.json() if resp.content else {"status": "ok"}
    except Exception:
        downstream_data = {"raw": resp.text[:250]}

    store.record_audit_event(
        correlation_id=correlation_id,
        environment=env_cfg.name,
        actor_email=user.email,
        actor_role=user.primary_role,
        action=action_name,
        resource=resource_label,
        outcome="success",
        details=sanitize_details(
            {
                "downstream_service": service_key,
                "status_code": resp.status_code,
                "path": downstream_path,
            }
        ),
    )

    result = ActionDispatchResult(
        correlation_id=correlation_id,
        environment=env_cfg.name,
        service=service_key,
        action=action_name,
        outcome="success",
        status_code=resp.status_code,
        idempotent_replay=False,
        downstream_result=downstream_data,
    )

    if idempotency_key:
        store.save_idempotency_record(
            idempotency_key=idempotency_key,
            actor_oid=user.oid,
            action=action_name,
            target_env=env_cfg.name,
            request_hash=req_hash,
            status_code=resp.status_code,
            response=result.model_dump(),
        )

    return result


async def proxy_scoped_read(
    *,
    env_param: Optional[str],
    header_target_env: Optional[str],
    user: AuthenticatedUser,
    required_role: ConsoleRole,
    service_key: str,
    downstream_path: str,
    correlation_id: str,
    params: Optional[dict[str, Any]] = None,
) -> Any:
    """Validate role + environment scope and proxy a GET request to a downstream service."""
    env_cfg = resolve_and_validate_target_env(
        env_param=env_param,
        header_target_env=header_target_env,
        user=user,
        required_role=required_role,
    )
    base_url = env_cfg.service_url(service_key)
    headers = {"X-Correlation-ID": correlation_id, "X-Target-Environment": env_cfg.name}
    token = await downstream_bearer(user, env_cfg, service_key)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        async with get_async_client(
            base_url=base_url, timeout=get_downstream_status_timeout()
        ) as client:
            resp = await client.get(downstream_path, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Downstream service '{service_key}' is unavailable.",
        ) from exc

    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=_safe_error_detail(resp))

    return resp.json()


async def fetch_active_brand_profile(
    *, env_name: str, correlation_id: str
) -> dict[str, Any]:
    """Fetch Portal's active brand tokens for ``env_name`` with fallback to editorial defaults."""
    env_cfg = get_environment_config(env_name)
    if env_cfg is None:
        return {**DEFAULT_BRAND_PROFILE, "source": "fallback"}

    try:
        async with get_async_client(
            base_url=env_cfg.portal_url,
            timeout=get_downstream_status_timeout(),
        ) as client:
            resp = await client.get(
                "/api/v1/brand/active",
                headers={"X-Correlation-ID": correlation_id},
            )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and "light_tokens" in data and "dark_tokens" in data:
                return {**data, "source": "portal"}
    except Exception:
        pass
    return {**DEFAULT_BRAND_PROFILE, "source": "fallback"}
