"""Concurrent status overview and unified audit aggregation with partial-outage resilience."""
from __future__ import annotations

import asyncio
from datetime import datetime
from time import perf_counter
from typing import Any, Optional

import httpx
from fastapi import HTTPException, status
from platform_core.notifications import NotificationFollows, filter_follow_events

from src.auth import AuthenticatedUser
from src.config import (
    EnvironmentConfig,
    get_downstream_status_timeout,
    get_environment_config,
    get_tenant_id,
)
from src.http_client import get_async_client
from src.models import (
    AuditEvent,
    AuditQueryResponse,
    OverviewResponse,
    ReadinessDiagnostic,
    ServiceStatusPanel,
    ServiceStatusValue,
)
from src.store import get_store, sanitize_details, utc_now_iso
from src.platform_auth import downstream_bearer

DOWNSTREAM_SERVICES = ("portal", "dictionary_api", "table_data_api")


def _require_env_viewer(env_name: str, user: AuthenticatedUser) -> EnvironmentConfig:
    env_cfg = get_environment_config(env_name)
    if env_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown target environment '{env_name}'.",
        )
    if not user.can_perform_in_environment("operations_viewer", env_cfg.roles_allowed_for(user.groups)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"User roles are not permitted in environment '{env_name}'.",
        )
    return env_cfg


def table_notification_follows(env_name: str, user: AuthenticatedUser) -> NotificationFollows:
    env_cfg = _require_env_viewer(env_name, user)
    store = get_store()
    return NotificationFollows(
        store.redis, namespace=store.key_prefix, topic="api-monitor",
        environment=env_cfg.name, principal_id=f"{get_tenant_id() or 'local'}:{user.oid}",
    )


def _resolve_diag_url(
    env_cfg: EnvironmentConfig, service_key: str, raw_diag: Optional[str]
) -> str:
    if raw_diag and raw_diag.startswith(("http://", "https://")):
        return raw_diag
    if service_key in env_cfg.diagnostics_links:
        return env_cfg.diagnostics_links[service_key]
    base = env_cfg.service_url(service_key)
    suffix = raw_diag if raw_diag and raw_diag.startswith("/") else "/health/ready"
    return f"{base}{suffix}"


async def _fetch_readiness(client: httpx.AsyncClient, *, correlation_id: str) -> ReadinessDiagnostic:
    response = await client.get(
        "/health/ready", headers={"X-Correlation-ID": correlation_id}, follow_redirects=False,
    )
    result = ReadinessDiagnostic(http_status=response.status_code)
    if response.status_code == 503:
        result.status = "not_ready"
    if response.status_code not in (200, 503):
        return result
    try:
        payload = response.json()
    except ValueError:
        return result
    if not isinstance(payload, dict):
        return result
    if response.status_code == 200 and payload.get("status") in ("ready", "ok"):
        result.status = "ready"
    if isinstance(payload.get("store_ok"), bool):
        result.store_ok = payload["store_ok"]
    return result


async def _fetch_single_status(
    *,
    env_cfg: EnvironmentConfig,
    service_key: str,
    user: AuthenticatedUser,
    correlation_id: str,
    timeout: float,
    trend_minutes: str | None = None,
    notification_since: datetime | None = None,
) -> ServiceStatusPanel:
    store = get_store()
    base_url = env_cfg.service_url(service_key)
    checked_at = utc_now_iso()
    prior = store.get_health_snapshot(env_cfg.name, service_key)

    headers = {"X-Correlation-ID": correlation_id, "X-Target-Environment": env_cfg.name}
    token = await downstream_bearer(user, env_cfg, service_key)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    probe_latency_ms = None
    readiness = ReadinessDiagnostic()
    try:
        async with get_async_client(base_url=base_url, timeout=timeout) as client:
            params = {"trend_minutes": trend_minutes} if trend_minutes else {}
            if notification_since is not None:
                params["include_notifications"] = "true"

            async def get_status() -> tuple[httpx.Response, int]:
                started = perf_counter()
                response = await client.get("/api/v1/admin/status", headers=headers, params=params)
                return response, round((perf_counter() - started) * 1000)

            status_result, readiness_result = await asyncio.gather(
                get_status(), _fetch_readiness(client, correlation_id=correlation_id), return_exceptions=True,
            )
            if isinstance(readiness_result, ReadinessDiagnostic):
                readiness = readiness_result
            if isinstance(status_result, BaseException):
                raise status_result
            resp, probe_latency_ms = status_result

        if resp.status_code >= 500:
            raise httpx.HTTPStatusError(
                f"Downstream returned HTTP {resp.status_code}",
                request=resp.request,
                response=resp,
            )
        if resp.status_code >= 400:
            # Non-5xx client/auth error from downstream -> mark degraded without losing prior healthy time.
            last_ok = prior.get("last_successful_at") if prior else None
            diag_url = _resolve_diag_url(env_cfg, service_key, None)
            failure_msg = f"HTTP {resp.status_code} from status endpoint"
            store.upsert_health_snapshot(
                env=env_cfg.name,
                service=service_key,
                status="degraded",
                version=prior.get("version", "unknown") if prior else "unknown",
                git_sha=prior.get("git_sha", "unknown") if prior else "unknown",
                checked_at=checked_at,
                last_successful_at=None,
                last_successful_sync_at=None,
                last_failure=failure_msg,
                metrics={},
                diagnostics_url=diag_url,
            )
            return ServiceStatusPanel(
                service=service_key,
                environment=env_cfg.name,
                status="degraded",
                version=prior.get("version", "unknown") if prior else "unknown",
                git_sha=prior.get("git_sha", "unknown") if prior else "unknown",
                checked_at=checked_at,
                last_successful_at=last_ok,
                last_successful_sync_at=prior.get("last_successful_sync_at") if prior else None,
                last_failure=failure_msg,
                stale=True,
                metrics={},
                diagnostics_url=diag_url,
                readiness=readiness,
                http_status=resp.status_code,
                probe_latency_ms=probe_latency_ms,
            )

        payload = resp.json()
        reported_status = str(payload.get("status") or "healthy").lower()
        if reported_status not in ("healthy", "degraded", "unavailable"):
            reported_status = "degraded"

        is_healthy = reported_status == "healthy"
        last_ok = checked_at if is_healthy else (prior.get("last_successful_at") if prior else None)
        diag_url = _resolve_diag_url(env_cfg, service_key, payload.get("diagnostics_url"))
        last_sync = payload.get("last_successful_sync_at")
        metrics = sanitize_details(payload.get("metrics") or {})
        events = metrics.pop("notification_events", [])
        base_metrics = {key: value for key, value in metrics.items() if key != "request_trend"}
        if notification_since is not None and is_healthy:
            metrics["notification_events"] = filter_follow_events(events, since=notification_since)
        version = str(payload.get("version") or "unknown")
        git_sha = str(payload.get("git_sha") or "unknown")
        last_failure = payload.get("last_failure")

        store.upsert_health_snapshot(
            env=env_cfg.name,
            service=service_key,
            status=reported_status,
            version=version,
            git_sha=git_sha,
            checked_at=checked_at,
            last_successful_at=last_ok,
            last_successful_sync_at=last_sync,
            last_failure=last_failure,
            metrics=base_metrics,
            diagnostics_url=diag_url,
        )
        return ServiceStatusPanel(
            service=service_key,
            environment=env_cfg.name,
            status=reported_status,  # type: ignore[arg-type]
            version=version,
            git_sha=git_sha,
            checked_at=str(payload.get("checked_at") or checked_at),
            last_successful_at=last_ok,
            last_successful_sync_at=last_sync,
            last_failure=last_failure,
            stale=not is_healthy,
            metrics=metrics,
            diagnostics_url=diag_url,
            readiness=readiness,
            http_status=resp.status_code,
            probe_latency_ms=probe_latency_ms,
        )

    except Exception as exc:
        last_ok = prior.get("last_successful_at") if prior else None
        diag_url = _resolve_diag_url(
            env_cfg, service_key, prior.get("diagnostics_url") if prior else None
        )
        http_code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        err_text = (
            f"HTTP {http_code}"
            if http_code
            else f"{type(exc).__name__}: {str(exc)[:160]}"
        )
        store.upsert_health_snapshot(
            env=env_cfg.name,
            service=service_key,
            status="unavailable",
            version=prior.get("version", "unknown") if prior else "unknown",
            git_sha=prior.get("git_sha", "unknown") if prior else "unknown",
            checked_at=checked_at,
            last_successful_at=None,
            last_successful_sync_at=None,
            last_failure=err_text,
            metrics=prior.get("metrics", {}) if prior else {},
            diagnostics_url=diag_url,
        )
        return ServiceStatusPanel(
            service=service_key,
            environment=env_cfg.name,
            status="unavailable",
            version=prior.get("version", "unknown") if prior else "unknown",
            git_sha=prior.get("git_sha", "unknown") if prior else "unknown",
            checked_at=checked_at,
            last_successful_at=last_ok,
            last_successful_sync_at=prior.get("last_successful_sync_at") if prior else None,
            last_failure=err_text,
            stale=True,
            metrics=prior.get("metrics", {}) if prior else {},
            diagnostics_url=diag_url,
            readiness=readiness,
            http_status=http_code,
            probe_latency_ms=probe_latency_ms,
        )


async def fetch_table_api_status(
    *, env_name: str, user: AuthenticatedUser, correlation_id: str,
    trend_minutes: str | None = None,
) -> ServiceStatusPanel:
    """Check Table Data API with the operator's permissions for this environment."""
    return await _fetch_single_status(
        env_cfg=_require_env_viewer(env_name, user),
        service_key="table_data_api",
        user=user,
        correlation_id=correlation_id,
        timeout=get_downstream_status_timeout(),
        trend_minutes=trend_minutes,
        notification_since=table_notification_follows(env_name, user).followed_since(),
    )


async def fetch_overview(
    *,
    env_name: str,
    user: AuthenticatedUser,
    correlation_id: str,
) -> OverviewResponse:
    """Concurrently poll all 3 downstream ``/api/v1/admin/status`` endpoints with outage isolation."""
    env_cfg = _require_env_viewer(env_name, user)
    timeout = get_downstream_status_timeout()
    checked_at = utc_now_iso()

    results = await asyncio.gather(
        *(
            _fetch_single_status(
                env_cfg=env_cfg,
                service_key=svc,
                user=user,
                correlation_id=correlation_id,
                timeout=timeout,
            )
            for svc in DOWNSTREAM_SERVICES
        ),
        return_exceptions=True,
    )

    panels: list[ServiceStatusPanel] = []
    for svc, item in zip(DOWNSTREAM_SERVICES, results):
        if isinstance(item, Exception):
            panels.append(
                ServiceStatusPanel(
                    service=svc,
                    environment=env_cfg.name,
                    status="unavailable",
                    checked_at=checked_at,
                    last_failure=type(item).__name__,
                    stale=True,
                    diagnostics_url=_resolve_diag_url(env_cfg, svc, None),
                )
            )
        else:
            panels.append(item)

    statuses = {p.status for p in panels}
    if statuses == {"healthy"}:
        overall: ServiceStatusValue = "healthy"
    elif statuses == {"unavailable"}:
        overall = "unavailable"
    else:
        overall = "degraded"

    return OverviewResponse(
        environment=env_cfg.name,
        overall_status=overall,
        checked_at=checked_at,
        correlation_id=correlation_id,
        services=panels,
    )


async def _fetch_service_audit(
    *,
    env_cfg: EnvironmentConfig,
    service_key: str,
    user: AuthenticatedUser,
    correlation_id: str,
    filter_correlation_id: Optional[str],
    actor: Optional[str],
    action: Optional[str],
    limit: int,
    timeout: float,
) -> tuple[str, list[dict[str, Any]], Optional[str]]:
    base_url = env_cfg.service_url(service_key)
    headers = {"X-Correlation-ID": correlation_id, "X-Target-Environment": env_cfg.name}
    token = await downstream_bearer(user, env_cfg, service_key)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    params: dict[str, Any] = {"limit": limit}
    if filter_correlation_id:
        params["correlation_id"] = filter_correlation_id
    if actor:
        params["actor"] = actor
    if action:
        params["action"] = action

    try:
        async with get_async_client(base_url=base_url, timeout=timeout) as client:
            resp = await client.get("/api/v1/admin/audit", params=params, headers=headers)
        if resp.status_code >= 400:
            return service_key, [], f"HTTP {resp.status_code}"
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            items = data["events"]
        elif isinstance(data, list):
            items = data
        else:
            items = []
        return service_key, items, None
    except Exception as exc:
        return service_key, [], type(exc).__name__


async def fetch_unified_audit(
    *,
    env_name: str,
    user: AuthenticatedUser,
    correlation_id: str,
    filter_correlation_id: Optional[str] = None,
    service: Optional[str] = None,
    actor: Optional[str] = None,
    action: Optional[str] = None,
    outcome: Optional[str] = None,
    limit: int = 100,
) -> AuditQueryResponse:
    """Aggregate and filter audit events across all 3 services + console dispatch log."""
    env_cfg = _require_env_viewer(env_name, user)
    timeout = get_downstream_status_timeout()

    target_services = (
        [service] if service in DOWNSTREAM_SERVICES else list(DOWNSTREAM_SERVICES)
    )
    if service == "admin-console":
        target_services = []

    downstream_results = await asyncio.gather(
        *(
            _fetch_service_audit(
                env_cfg=env_cfg,
                service_key=svc,
                user=user,
                correlation_id=correlation_id,
                filter_correlation_id=filter_correlation_id,
                actor=actor,
                action=action,
                limit=limit,
                timeout=timeout,
            )
            for svc in target_services
        ),
        return_exceptions=True,
    )

    merged: list[AuditEvent] = []
    unavailable: list[str] = []

    for svc, res in zip(target_services, downstream_results):
        if isinstance(res, Exception):
            unavailable.append(svc)
            continue
        svc_key, rows, err = res
        if err is not None:
            unavailable.append(svc_key)
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            merged.append(
                AuditEvent(
                    event_id=str(row.get("event_id") or ""),
                    correlation_id=str(row.get("correlation_id") or ""),
                    service=str(row.get("service") or svc_key),
                    environment=str(row.get("environment") or env_cfg.name),
                    actor_email=str(row.get("actor_email") or "unknown"),
                    actor_role=str(row.get("actor_role") or "unknown"),
                    action=str(row.get("action") or ""),
                    resource=str(row.get("resource") or ""),
                    outcome=str(row.get("outcome") or "unknown"),
                    created_at=str(row.get("created_at") or ""),
                    details=sanitize_details(row.get("details") or {}),
                )
            )

    if service is None or service == "admin-console":
        local_rows = get_store().list_audit_events(
            environment=env_cfg.name,
            correlation_id=filter_correlation_id,
            actor=actor,
            action=action,
            outcome=outcome,
            limit=limit,
        )
        for row in local_rows:
            merged.append(AuditEvent(**row))

    # Apply unified filters across both downstream and local events.
    filtered: list[AuditEvent] = []
    seen: set[tuple[str, str]] = set()
    for ev in merged:
        key = (ev.service, ev.event_id)
        if ev.event_id and key in seen:
            continue
        if ev.event_id:
            seen.add(key)
        if filter_correlation_id and ev.correlation_id != filter_correlation_id:
            continue
        if service and ev.service != service:
            continue
        if actor and actor.lower() not in ev.actor_email.lower():
            continue
        if action and action.lower() not in ev.action.lower():
            continue
        if outcome and ev.outcome.lower() != outcome.lower():
            continue
        filtered.append(ev)

    filtered.sort(key=lambda e: e.created_at, reverse=True)
    bounded = filtered[:limit]
    return AuditQueryResponse(
        environment=env_cfg.name,
        correlation_id=correlation_id,
        total=len(bounded),
        events=bounded,
        unavailable_services=unavailable,
    )
