"""Auditable admin action dispatcher with role/environment guards and Redis idempotency."""
from __future__ import annotations

import json
import threading
import time
import uuid
from hashlib import sha256
from typing import Any, Optional

import httpx
from fastapi import HTTPException, status
from platform_core.admin import validate_target_environment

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
    required_role: ConsoleRole | tuple[ConsoleRole, ...],
) -> EnvironmentConfig:
    """Validate ``env`` vs ``X-Target-Environment`` (409) and caller role/env scope (403)."""
    norm_param = (env_param or "").strip().lower() or None
    norm_header = (header_target_env or "").strip().lower() or None

    if norm_param and norm_header:
        validate_target_environment(norm_header, expected_env=norm_param, required=True)

    target_env = norm_param or norm_header or "development"
    env_cfg = get_environment_config(target_env)
    if env_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Unknown or unconfigured target environment '{target_env}'.",
        )

    roles_needed = (required_role,) if isinstance(required_role, str) else tuple(required_role)
    if not any(user.has_role(role) for role in roles_needed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role '{', '.join(roles_needed)}' is required for this action.",
        )

    allowed_in_env = env_cfg.roles_allowed_for(user.groups)
    if not any(user.can_perform_in_environment(role, allowed_in_env) for role in roles_needed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role is not authorized to perform actions in '{target_env}'.",
        )
    return env_cfg


def _safe_error_detail(resp: httpx.Response) -> Any:
    try:
        body = resp.json()
        if isinstance(body, dict) and "detail" in body:
            return body["detail"]
        return body
    except Exception:
        return resp.text[:300] or f"HTTP {resp.status_code}"


def _build_idempotency_payload(
    method: str,
    downstream_path: str,
    payload: Optional[dict[str, Any]],
    files: dict[str, tuple[str, bytes, str]] | None,
) -> dict[str, Any]:
    """Build canonical payload dict hashed for action idempotency."""
    idemp_payload: dict[str, Any] = {
        "method": method.upper(),
        "path": downstream_path,
        "payload": payload or {},
    }
    if files:
        idemp_payload["files"] = {
            name: sha256(content).hexdigest() for name, (_, content, _) in files.items()
        }
    return idemp_payload


def _reserve_action_idempotency(
    *,
    store: Any,
    user_oid: str,
    scoped_action: str,
    idempotency_key: Optional[str],
    idemp_payload: dict[str, Any],
    correlation_id: str,
) -> tuple[Optional[str], Optional[str], Optional[str], ActionDispatchResult | None]:
    """Reserve a Redis NX idempotency slot or return a replayed ``ActionDispatchResult``."""
    if not idempotency_key:
        return None, None, None, None
    idem_redis_key = store.idempotency._redis_key(user_oid, scoped_action, idempotency_key)
    idem_payload_hash = store.idempotency.compute_payload_hash(idemp_payload)
    idem_reservation = json.dumps({"payload_hash": idem_payload_hash, "pending": uuid.uuid4().hex})
    if not store.redis.set(idem_redis_key, idem_reservation, nx=True, ex=store.idempotency.ttl_seconds):
        cached = store.idempotency.check(
            actor=user_oid,
            action=scoped_action,
            idempotency_key=idempotency_key,
            payload=idemp_payload,
        )
        if cached is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency reservation changed. Retry the request.",
            )
        cached_resp = dict(cached["body"])
        cached_resp["idempotent_replay"] = True
        cached_resp["correlation_id"] = correlation_id
        return None, None, None, ActionDispatchResult(**cached_resp)
    return idem_redis_key, idem_payload_hash, idem_reservation, None


async def _send_downstream_mutation(
    *,
    env_cfg: Any,
    service_key: str,
    user: AuthenticatedUser,
    method: str,
    downstream_path: str,
    action_name: str,
    resource_label: str,
    correlation_id: str,
    idempotency_key: Optional[str],
    payload: Optional[dict[str, Any]],
    files: dict[str, tuple[str, bytes, str]] | None,
    release_fn: Any,
) -> httpx.Response:
    """Attach auth/correlation headers and send a mutating HTTP request downstream."""
    store = get_store()
    headers: dict[str, str] = {
        "X-Correlation-ID": correlation_id,
        "X-Target-Environment": env_cfg.name,
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    try:
        token = await downstream_bearer(user, env_cfg, service_key)
    except Exception:
        release_fn()
        raise
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        async with get_async_client(
            base_url=env_cfg.service_url(service_key),
            timeout=get_downstream_action_timeout(),
        ) as client:
            resp = await client.request(
                method=method.upper(),
                url=downstream_path,
                json=payload if not files else None,
                data=payload if files else None,
                files=files,
                headers=headers,
            )
    except httpx.HTTPError as exc:
        release_fn()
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
        release_fn()
        outcome = "conflict" if resp.status_code == 409 else "denied" if resp.status_code in (401, 403) else "error"
        store.record_audit_event(
            correlation_id=correlation_id,
            environment=env_cfg.name,
            actor_email=user.email,
            actor_role=user.primary_role,
            action=action_name,
            resource=resource_label,
            outcome=outcome,
            details={"downstream_service": service_key, "status_code": resp.status_code},
        )
        raise HTTPException(status_code=resp.status_code, detail=_safe_error_detail(resp))
    return resp


async def dispatch_mutating_action(
    *,
    env_param: Optional[str],
    header_target_env: Optional[str],
    user: AuthenticatedUser,
    required_role: ConsoleRole | tuple[ConsoleRole, ...],
    service_key: str,
    method: str,
    downstream_path: str,
    action_name: str,
    resource_label: str,
    correlation_id: str,
    idempotency_key: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
) -> ActionDispatchResult:
    """Validate role + env scope, enforce Redis idempotency, dispatch downstream, and record audit."""
    env_cfg = resolve_and_validate_target_env(
        env_param=env_param,
        header_target_env=header_target_env,
        user=user,
        required_role=required_role,
    )
    store = get_store()
    idemp_payload = _build_idempotency_payload(method, downstream_path, payload, files)
    idem_key, idem_hash, idem_res, replayed = _reserve_action_idempotency(
        store=store,
        user_oid=user.oid,
        scoped_action=f"{action_name}:{env_cfg.name}",
        idempotency_key=idempotency_key,
        idemp_payload=idemp_payload,
        correlation_id=correlation_id,
    )
    if replayed is not None:
        return replayed

    def _release_reservation() -> None:
        if idem_key and idem_res:
            store.redis.execute_if_value(idem_key, idem_res, lambda pipe: pipe.delete(idem_key))

    resp = await _send_downstream_mutation(
        env_cfg=env_cfg,
        service_key=service_key,
        user=user,
        method=method,
        downstream_path=downstream_path,
        action_name=action_name,
        resource_label=resource_label,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
        payload=payload,
        files=files,
        release_fn=_release_reservation,
    )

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
        details=sanitize_details({"downstream_service": service_key, "status_code": resp.status_code, "path": downstream_path}),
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

    if idem_key and idem_res and idem_hash:
        completed = json.dumps(
            {"payload_hash": idem_hash, "status_code": resp.status_code, "body": result.model_dump()},
            default=str,
        )
        if not store.redis.compare_and_set(idem_key, idem_res, completed, ttl_seconds=store.idempotency.ttl_seconds):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency reservation expired before the response was saved.",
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


_BRAND_CACHE_LOCK = threading.Lock()
_BRAND_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BRAND_CACHE_TTL_S = 30.0
_BRAND_ERROR_TTL_S = 10.0


def clear_brand_cache(env_name: str | None = None) -> None:
    """Clear cached active brand profile entries (for a single env or all envs)."""
    with _BRAND_CACHE_LOCK:
        if env_name is None:
            _BRAND_CACHE.clear()
        else:
            _BRAND_CACHE.pop(env_name.strip().lower(), None)


async def fetch_active_brand_profile(
    *, env_name: str, correlation_id: str
) -> dict[str, Any]:
    """Fetch Portal's active brand tokens for ``env_name`` with bounded TTL cache and fallback."""
    cache_key = (env_name or "").strip().lower()
    now = time.monotonic()
    with _BRAND_CACHE_LOCK:
        cached = _BRAND_CACHE.get(cache_key)
        if cached is not None and now < cached[0]:
            return {**cached[1]}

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
                result = {**data, "source": "portal"}
                with _BRAND_CACHE_LOCK:
                    _BRAND_CACHE[cache_key] = (time.monotonic() + _BRAND_CACHE_TTL_S, result)
                return {**result}
    except Exception:
        pass
    fallback = {**DEFAULT_BRAND_PROFILE, "source": "fallback"}
    with _BRAND_CACHE_LOCK:
        _BRAND_CACHE[cache_key] = (time.monotonic() + _BRAND_ERROR_TTL_S, fallback)
    return {**fallback}
