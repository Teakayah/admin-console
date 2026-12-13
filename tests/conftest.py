"""Shared fixtures and deterministic ASGI downstream service mocks for Admin Console tests."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.testclient import TestClient

from src.auth import reset_jwks_cache
from src.config import BASE_DIR, DEFAULT_DARK_TOKENS, DEFAULT_LIGHT_TOKENS
from src.http_client import clear_http_overrides, register_service_transport
from src.main import app
from src.store import InMemoryRedisClient, reset_store


@dataclass
class DownstreamSimState:
    """Mutable state inspected and mutated by test assertions."""

    environment: str = "development"
    portal_fail: bool = False
    dictionary_fail: bool = False
    table_api_fail: bool = False
    table_api_notifications: list[dict[str, Any]] = field(default_factory=list)
    call_counts: dict[str, int] = field(default_factory=dict)
    idempotency_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    audit_events: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: {"portal": [], "dictionary_api": [], "table_data_api": []}
    )
    brand_versions: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "version": 1,
                "company_name": "Data Platform",
                "logo_url": "/logo-mark.svg",
                "logo_alt_en": "Company logo",
                "logo_alt_fr": "Logo de l'entreprise",
                "default_theme_mode": "system",
                "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
                "dark_tokens": dict(DEFAULT_DARK_TOKENS),
                "published_by": "system",
                "published_at": "2026-12-01T00:00:00Z",
            }
        ]
    )
    access_requests: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "request_id": "req-1",
                "requester_email": "analyst@research-org.ca",
                "workspace_name": "Finance Grants",
                "status": "pending",
            }
        ]
    )
    datasets: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "catalog": "main",
                "schema": "finance",
                "table": "grant_awards",
                "classification": "internal",
                "allowed_columns": ["award_id", "amount"],
                "status": "approved",
            }
        ]
    )
    workloads: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "workload_id": "wl-1",
                "entra_app_id": "app-etl-001",
                "uc_principal": "sp_etl_finance",
                "allowed_datasets": ["main.finance.grant_awards"],
                "status": "active",
            }
        ]
    )
    quotas: dict[str, Any] = field(
        default_factory=lambda: {
            "max_concurrent_queries_per_caller": 10,
            "max_concurrent_exports_per_caller": 3,
            "warehouse_max_concurrency": 20,
            "default_query_timeout_seconds": 30,
        }
    )
    exports: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "job_id": "exp-001",
                "table_full_name": "main.finance.grant_awards",
                "status": "running",
                "caller_email": "analyst@research-org.ca",
            }
        ]
    )


def _check_env_and_record(
    state: DownstreamSimState,
    service: str,
    action: str,
    resource: str,
    target_env: str | None,
    correlation_id: str | None,
    idempotency_key: str | None,
    response: Response,
) -> dict[str, Any] | None:
    if correlation_id:
        response.headers["X-Correlation-ID"] = correlation_id
    if target_env and target_env != state.environment:
        raise HTTPException(status_code=409, detail="Downstream environment mismatch")
    if idempotency_key:
        cache_key = f"{service}:{action}:{idempotency_key}"
        if cache_key in state.idempotency_cache:
            return state.idempotency_cache[cache_key]
    state.call_counts[action] = state.call_counts.get(action, 0) + 1
    state.audit_events[service].append(
        {
            "event_id": f"{service}-ev-{len(state.audit_events[service]) + 1}",
            "correlation_id": correlation_id or "none",
            "service": service,
            "environment": state.environment,
            "actor_email": "operator@research-org.ca",
            "actor_role": "service_operator",
            "action": action,
            "resource": resource,
            "outcome": "success",
            "created_at": "2026-12-01T19:30:00Z",
            "details": {"source": "downstream-mock"},
        }
    )
    return None


def build_downstream_apps(state: DownstreamSimState) -> tuple[FastAPI, FastAPI, FastAPI]:
    portal_app = FastAPI()
    dict_app = FastAPI()
    table_app = FastAPI()

    @portal_app.get("/health/ready")
    async def portal_ready():
        return {"status": "ready"}

    @dict_app.get("/health/ready")
    async def dictionary_ready():
        if state.dictionary_fail:
            raise httpx.ConnectTimeout("Dictionary API readiness timed out")
        return {"status": "ok"}

    @table_app.get("/health/ready")
    async def table_ready(response: Response, authorization: str | None = Header(default=None)):
        assert authorization is None
        if state.table_api_fail:
            response.status_code = 503
        return {
            "status": "unavailable" if state.table_api_fail else "ready",
            "store_ok": not state.table_api_fail,
            "internal_detail": "private downstream details",
        }

    @portal_app.get("/api/v1/admin/status")
    async def portal_status():
        state.call_counts["portal_status"] = state.call_counts.get("portal_status", 0) + 1
        if state.portal_fail:
            raise HTTPException(status_code=503, detail="Portal unavailable")
        return {
            "service": "data-portal",
            "environment": state.environment,
            "version": "1.2.0",
            "git_sha": "abc1234",
            "status": "healthy",
            "checked_at": "2026-12-01T19:00:00Z",
            "last_successful_sync_at": "2026-12-01T18:55:00Z",
            "last_failure": None,
            "metrics": {"active_dashboards": 14},
            "diagnostics_url": "/health/ready",
        }

    @portal_app.get("/api/v1/admin/audit")
    async def portal_audit(correlation_id: str | None = None):
        if state.portal_fail:
            raise HTTPException(status_code=503, detail="Portal audit unavailable")
        evs = state.audit_events["portal"]
        if correlation_id:
            evs = [e for e in evs if e["correlation_id"] == correlation_id]
        return evs

    @portal_app.post("/api/v1/admin/pbi-sync")
    async def portal_pbi_sync(
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        cached = _check_env_and_record(
            state,
            "portal",
            "pbi_sync",
            "pbi:workspaces",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        if cached is not None:
            return cached
        res = {"status": "synced", "workspaces": 4, "correlation_id": x_correlation_id}
        if idempotency_key:
            state.idempotency_cache[f"portal:pbi_sync:{idempotency_key}"] = res
        return res

    @portal_app.get("/api/v1/brand/active")
    async def portal_brand_active():
        if state.portal_fail:
            raise HTTPException(status_code=503, detail="Portal unavailable")
        return state.brand_versions[-1]

    @portal_app.get("/api/v1/admin/brand/profiles")
    async def portal_brand_profiles():
        return list(reversed(state.brand_versions))

    @portal_app.post("/api/v1/admin/brand/preview")
    async def portal_brand_preview(request: Request):
        body = await request.json()
        return {"valid": True, "contrast_checks": {"ink_on_paper": 17.5}, "profile": body}

    @portal_app.post("/api/v1/admin/brand/publish")
    async def portal_brand_publish(
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        cached = _check_env_and_record(
            state,
            "portal",
            "brand_publish",
            "brand:active",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        if cached is not None:
            return cached
        body = await request.json()
        new_ver = {
            **body,
            "version": len(state.brand_versions) + 1,
            "published_by": "brand.admin@research-org.ca",
            "published_at": "2026-12-01T19:35:00Z",
        }
        state.brand_versions.append(new_ver)
        return new_ver

    @portal_app.post("/api/v1/admin/brand/restore/{version}")
    async def portal_brand_restore(
        version: int,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state,
            "portal",
            "brand_restore",
            f"brand:v{version}",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        match = next((p for p in state.brand_versions if p["version"] == version), None)
        if not match:
            raise HTTPException(status_code=404, detail="Brand version not found")
        restored = {
            **match,
            "version": len(state.brand_versions) + 1,
            "published_at": "2026-12-01T19:40:00Z",
        }
        state.brand_versions.append(restored)
        return restored

    @portal_app.post("/api/v1/admin/brand/reset")
    async def portal_brand_reset(
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state,
            "portal",
            "brand_reset",
            "brand:default",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        default_prof = {
            **state.brand_versions[0],
            "version": len(state.brand_versions) + 1,
        }
        state.brand_versions.append(default_prof)
        return default_prof

    @portal_app.get("/api/v1/admin/access-requests")
    async def portal_list_requests():
        return state.access_requests

    @portal_app.put("/api/v1/admin/access-requests/{request_id}")
    async def portal_decide_request(
        request_id: str,
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state,
            "portal",
            "access_request_decide",
            f"access:{request_id}",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        body = await request.json()
        for item in state.access_requests:
            if item["request_id"] == request_id:
                item["status"] = body["status"]
                return item
        raise HTTPException(status_code=404, detail="Access request not found")

    # ---- Dictionary API ----

    @dict_app.get("/api/v1/admin/status")
    async def dict_status():
        state.call_counts["dictionary_status"] = state.call_counts.get("dictionary_status", 0) + 1
        if state.dictionary_fail:
            raise httpx.ConnectTimeout("Dictionary API timed out")
        return {
            "service": "data-dictionary",
            "environment": state.environment,
            "version": "2.1.0",
            "git_sha": "def5678",
            "status": "healthy",
            "checked_at": "2026-12-01T19:00:00Z",
            "last_successful_sync_at": "2026-12-01T18:50:00Z",
            "last_failure": None,
            "metrics": {"tables_indexed": 42, "pending_sync": 0},
            "diagnostics_url": "/health/ready",
        }

    @dict_app.get("/api/v1/admin/audit")
    async def dict_audit(correlation_id: str | None = None):
        if state.dictionary_fail:
            raise HTTPException(status_code=503, detail="Dictionary unavailable")
        evs = state.audit_events["dictionary_api"]
        if correlation_id:
            evs = [e for e in evs if e["correlation_id"] == correlation_id]
        return evs

    @dict_app.post("/api/v1/admin/sync/trigger")
    async def dict_sync_trigger(
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        cached = _check_env_and_record(
            state,
            "dictionary_api",
            "dict_sync",
            "uc:catalog",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        if cached is not None:
            return cached
        res = {"job_id": "job-101", "status": "queued"}
        if idempotency_key:
            state.idempotency_cache[f"dictionary_api:dict_sync:{idempotency_key}"] = res
        return res

    @dict_app.post("/api/v1/admin/sync/retry/{job_id}")
    async def dict_sync_retry(
        job_id: str,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state,
            "dictionary_api",
            "dict_sync_retry",
            f"job:{job_id}",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        return {"job_id": job_id, "status": "requeued"}

    @dict_app.post("/api/v1/admin/groups-cache/flush")
    async def dict_flush_groups(
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state,
            "dictionary_api",
            "groups_cache_flush",
            "cache:groups",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        return {"flushed": True}

    @dict_app.get("/api/v1/admin/catalog/tables")
    async def dict_catalog_tables(search: str | None = None):
        items = [
            {
                "full_name": "main.finance.grant_awards",
                "catalog_name": "main",
                "schema_name": "finance",
                "table_name": "grant_awards",
                "description": "Awarded research grants",
                "steward_email": "finance.steward@research-org.ca",
                "domain": "Finance",
                "dq_score": "96",
                "dq_status": "PASS",
                "table_type": "MANAGED",
                "select_principals": ["finance_analysts", "research_analysts"],
                "select_principal_count": 2,
                "browse_only_count": 1,
            }
        ]
        if search:
            items = [i for i in items if search.lower() in i["full_name"].lower()]
        return items

    @dict_app.get("/api/v1/admin/catalog/tables/{catalog}/{schema}/{table}/permissions")
    async def dict_catalog_permissions(catalog: str, schema: str, table: str):
        full_name = f"{catalog}.{schema}.{table}"
        if full_name != "main.finance.grant_awards":
            raise HTTPException(status_code=404, detail="Table not found in catalog")
        return {
            "full_name": full_name,
            "catalog_name": catalog,
            "schema_name": schema,
            "table_name": table,
            "description": "Awarded research grants",
            "steward_email": "finance.steward@research-org.ca",
            "domain": schema.title(),
            "dq_score": "96",
            "dq_status": "PASS",
            "table_type": "MANAGED",
            "columns": [
                {"column_name": "award_id", "data_type": "BIGINT", "description": "Award ID", "pii_hint": None},
                {"column_name": "amount", "data_type": "DECIMAL(18,2)", "description": "Amount", "pii_hint": None},
                {"column_name": "pi_email", "data_type": "STRING", "description": "PI email", "pii_hint": "Email"},
            ],
            "select_principals": ["finance_analysts", "research_analysts"],
            "browse_only_principals": ["all_employees_browse"],
            "browse_only_count": 1,
            "is_public": False,
        }

    # ---- Table Data API ----

    @table_app.get("/api/v1/admin/status")
    async def table_status(trend_minutes: int | None = None, include_notifications: bool = False):
        state.call_counts["table_api_status"] = state.call_counts.get("table_api_status", 0) + 1
        if state.table_api_fail:
            raise HTTPException(status_code=503, detail="Table Data API warehouse offline")
        trend = {}
        if trend_minutes:
            state.call_counts[f"table_api_trend_{trend_minutes}"] = state.call_counts.get(f"table_api_trend_{trend_minutes}", 0) + 1
            points = [
                {"minute": f"2026-12-01T18:{minute}:00Z", "requests": count, "error_rate": rate,
                 "server_errors": errors, "p95_ms": p95, "p95_overflow": False}
                for minute, count, errors, rate, p95 in [(57, 12, 2, 16.67, 250), (58, 11, 1, 9.09, 100), (59, 17, 3, 17.65, 500)]
            ]
            cache_pts = [
                {"minute": f"2026-12-01T18:{minute}:00Z", "requests": 15, "hit_rate_pct": rate,
                 "hit_p95_ms": 12, "miss_p95_ms": 480, "warehouse_queries_avoided": 12}
                for minute, rate in [(57, 75.0), (58, 82.0), (59, 88.5)]
            ]
            trend = {
                "request_trend": {"window_minutes": trend_minutes, "series": {"": points, "POST /api/v1/exports": points}},
                "cache_trend": {"window_minutes": trend_minutes, "series": cache_pts},
            }
        return {
            "service": "table-data-api",
            "environment": state.environment,
            "version": "1.0.0",
            "git_sha": "ghi9012",
            "status": "healthy",
            "checked_at": "2026-12-01T19:00:00Z",
            "last_successful_sync_at": "2026-12-01T18:59:00Z",
            "last_failure": None,
            "metrics": {
                "active_executions": 1,
                "queued_exports": 2,
                "running_exports": 3,
                "approved_datasets": len(state.datasets),
                "oldest_queued_export_age_seconds": 92,
                "failed_exports_last_hour": 4,
                "request_window_minutes": 5,
                **trend,
                **({"notification_events": state.table_api_notifications} if include_notifications else {}),
                "request_traffic": [{
                    "method": "POST", "route": "/api/v1/exports", "requests": 23,
                    "server_errors": 2, "throttled": 1, "p95_ms": 250,
                }],
                "cache_summary": {
                    "hit_rate_pct": 85.0,
                    "hits_total": 34,
                    "hits_warmed": 24,
                    "hits_ondemand": 10,
                    "misses": 6,
                    "stale_hits": 0,
                    "bypasses": 1,
                    "backend_errors": 0,
                    "coalesced": 2,
                    "warehouse_queries_avoided": 36,
                    "warmup_coverage_pct": 70.6,
                    "hit_p95_ms": 15,
                    "miss_p95_ms": 480,
                    "latency_saved_ms": 465,
                    "total_cached_entries": 12,
                    "total_cached_bytes": 24576,
                },
                "warmup_summary": {
                    "status": "completed",
                    "trigger": "daily_etl",
                    "datasets_processed": 1,
                    "pages_warmed": 8,
                    "completed_at": "2026-12-01T06:00:00Z",
                },
                "dataset_cache_metrics": [
                    {
                        "dataset_id": "main.finance.grant_awards",
                        "cache_scope": "group_shared",
                        "cache_ttl_seconds": 86400,
                        "hit_rate_pct": 85.0,
                        "hits_total": 34,
                        "misses": 6,
                        "hit_p95_ms": 15,
                        "miss_p95_ms": 480,
                        "warehouse_queries_avoided": 36,
                        "active_epoch": 2,
                    }
                ],
                "recent_request_errors": [
                    {"method": "POST", "route": "/api/v1/exports", "status": code,
                     "correlation_id": cid, "checked_at": "2026-12-01T19:00:00Z"}
                    for code, cid in [(429, "support-42"), (503, "support-503")]
                ],
                "alert_evaluation": {
                    "active": ["export_queue_stalled", "server_errors_sustained"],
                    "details": {
                        "export_queue_stalled": {
                            "since": "2026-12-01T18:55:00Z",
                            "checks": [{"signal": "queued_export", "seconds": 320, "threshold_seconds": 300}],
                        },
                        "server_errors_sustained": {
                            "since": "2026-12-01T18:58:00Z",
                            "minimum_errors": 5,
                            "minimum_error_rate": 10,
                            "routes": {"POST /api/v1/exports": [
                                {"errors": 5, "requests": 12}, {"errors": 6, "requests": 11},
                            ]},
                        },
                    },
                },
            },
            "diagnostics_url": "/health/ready",
        }

    @table_app.get("/api/v1/admin/audit")
    async def table_audit(correlation_id: str | None = None):
        if state.table_api_fail:
            raise HTTPException(status_code=503, detail="Table API audit unavailable")
        evs = state.audit_events["table_data_api"]
        if correlation_id:
            evs = [e for e in evs if e["correlation_id"] == correlation_id]
        return evs

    @table_app.get("/api/v1/admin/exports")
    async def table_exports():
        return state.exports

    @table_app.post("/api/v1/admin/exports/{job_id}/cancel")
    async def table_export_cancel(
        job_id: str,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state,
            "table_data_api",
            "export_cancel",
            f"export:{job_id}",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        for job in state.exports:
            if job["job_id"] == job_id:
                job["status"] = "cancelled"
                return job
        raise HTTPException(status_code=404, detail="Export job not found")

    @table_app.get("/api/v1/admin/datasets")
    async def table_datasets():
        return state.datasets

    @table_app.post("/api/v1/admin/datasets")
    @table_app.put("/api/v1/admin/datasets")
    async def table_dataset_upsert(
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        body = await request.json()
        _check_env_and_record(
            state,
            "table_data_api",
            "dataset_upsert",
            f"{body.get('catalog')}.{body.get('schema')}.{body.get('table')}",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        state.datasets.append(body)
        return body

    @table_app.put("/api/v1/admin/datasets/{dataset_id}")
    async def table_dataset_patch(
        dataset_id: str,
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        body = await request.json()
        _check_env_and_record(
            state,
            "table_data_api",
            "dataset_update",
            dataset_id,
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        for ds in state.datasets:
            ds_id = ds.get("dataset_id") or f"{ds.get('catalog')}.{ds.get('schema')}.{ds.get('table')}"
            if ds_id == dataset_id:
                ds.update(body)
                return ds
        raise HTTPException(status_code=404, detail="Dataset policy not found")

    @table_app.get("/api/v1/admin/workloads")
    async def table_workloads():
        return state.workloads

    @table_app.post("/api/v1/admin/workloads")
    async def table_workload_create(
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        body = await request.json()
        wl_id = body.get("workload_id") or f"wl-{len(state.workloads) + 1}"
        _check_env_and_record(
            state,
            "table_data_api",
            "workload_create",
            wl_id,
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        item = {"workload_id": wl_id, **body}
        state.workloads.append(item)
        return item

    @table_app.put("/api/v1/admin/workloads/{workload_id}")
    async def table_workload_update(
        workload_id: str,
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        body = await request.json()
        _check_env_and_record(
            state,
            "table_data_api",
            "workload_update",
            workload_id,
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        return {"workload_id": workload_id, **body}

    @table_app.delete("/api/v1/admin/workloads/{workload_id}")
    async def table_workload_delete(
        workload_id: str,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state,
            "table_data_api",
            "workload_delete",
            workload_id,
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        state.workloads = [w for w in state.workloads if w["workload_id"] != workload_id]
        return {"deleted": workload_id}

    @table_app.get("/api/v1/admin/quotas")
    async def table_quotas_get(scope: str = "default"):
        return {**state.quotas, "scope": scope}

    @table_app.put("/api/v1/admin/quotas")
    async def table_quotas_put(
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        body = await request.json()
        _check_env_and_record(
            state,
            "table_data_api",
            "quotas_update",
            "quotas",
            x_target_environment,
            x_correlation_id,
            idempotency_key,
            response,
        )
        state.quotas.update(body)
        return state.quotas

    @table_app.get("/api/v1/developer/onboarding")
    async def table_onboarding():
        return {
            "docs_url": "http://localhost:8090/docs",
            "delegated_scope": "TableData.Read",
            "workload_role": "TableData.Workload.Read",
        }

    @table_app.post("/api/v1/admin/cache/refresh")
    async def table_cache_refresh(
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        body = await request.json() if await request.body() else {}
        _check_env_and_record(
            state, "table_data_api", "cache_refresh", "all",
            x_target_environment, x_correlation_id, idempotency_key, response,
        )
        return {"status": "completed", "pages_warmed": 8, "trigger": body.get("trigger", "manual")}

    @table_app.post("/api/v1/admin/datasets/{dataset_id}/cache/warm")
    async def table_dataset_warm(
        dataset_id: str,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state, "table_data_api", "cache_warm", dataset_id,
            x_target_environment, x_correlation_id, idempotency_key, response,
        )
        return {"dataset_id": dataset_id, "status": "completed", "pages_warmed": 2}

    @table_app.post("/api/v1/admin/datasets/{dataset_id}/cache/invalidate")
    async def table_dataset_invalidate(
        dataset_id: str,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state, "table_data_api", "cache_invalidate", dataset_id,
            x_target_environment, x_correlation_id, idempotency_key, response,
        )
        return {"dataset_id": dataset_id, "active_epoch": 3, "invalidated": True}

    @table_app.get("/api/v1/admin/datasets/{dataset_id}/cache/hot-queries")
    async def table_dataset_hot_queries(dataset_id: str):
        return [
            {"shape_id": "shape-na-1", "columns": ["award_id", "amount"], "filters": [], "page_size": 100, "count": 42}
        ]

    @table_app.post("/api/v1/admin/datasets/{dataset_id}/preflight")
    async def table_dataset_preflight(
        dataset_id: str,
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        _check_env_and_record(
            state, "table_data_api", "dataset_preflight", dataset_id,
            x_target_environment, x_correlation_id, idempotency_key, response,
        )
        return {
            "dataset_id": dataset_id,
            "overall_status": "pass",
            "ready_to_serve": True,
            "checked_at": "2026-12-01T00:00:00Z",
            "checks": [
                {"name": "policy_approval", "status": "pass", "detail": "Approved"},
                {"name": "table_and_columns", "status": "pass", "detail": "Verified"},
                {"name": "entra_permissions", "status": "pass", "detail": "Synced"},
                {"name": "workload_bindings", "status": "pass", "detail": "Aligned"},
                {"name": "cache_and_warmup", "status": "pass", "detail": "Valid"},
                {"name": "dry_run_query", "status": "pass", "detail": "1 sample row"},
            ],
        }

    @table_app.post("/api/v1/admin/datasets/{dataset_id}/try-query")
    async def table_admin_try_query(dataset_id: str, request: Request, response: Response):
        state.call_counts["table_admin_try_query"] = state.call_counts.get("table_admin_try_query", 0) + 1
        body = await request.json() if await request.body() else {}
        cols = body.get("columns") or ["award_id", "amount"]
        limit = min(5, max(1, int(body.get("page_size") or 5)))
        response.headers["X-Cache"] = "HIT"
        response.headers["ETag"] = f'W/"{dataset_id}:e1:mock:abc:o0"'
        response.headers["X-Data-Freshness"] = "2026-12-01T06:00:00Z"
        return {
            "query_id": "q-mock-try-1",
            "table": dataset_id,
            "snapshot_id": "snap-1",
            "columns": cols,
            "rows": [{c: f"val-{i}-{c}" for c in cols} for i in range(limit)],
            "row_count": limit,
            "page_size": limit,
            "has_more": False,
            "masked_columns": ["email"] if "email" in cols else [],
            "applied_row_filters": {"region": ["NA"]},
        }

    @table_app.post("/api/v1/tables/{catalog}/{schema}/{table}/query")
    async def table_consumer_query(catalog: str, schema: str, table: str, request: Request, response: Response):
        body = await request.json() if await request.body() else {}
        ds_id = f"{catalog}.{schema}.{table}"
        cols = body.get("columns") or ["award_id", "amount"]
        limit = min(5, max(1, int(body.get("page_size") or 5)))
        response.headers["X-Cache"] = "HIT"
        response.headers["ETag"] = f'W/"{ds_id}:e1:mock:abc:o0"'
        response.headers["X-Data-Freshness"] = "2026-12-01T06:00:00Z"
        return {
            "query_id": "q-mock-try-1",
            "table": ds_id,
            "snapshot_id": "snap-1",
            "columns": cols,
            "rows": [{c: f"val-{i}-{c}" for c in cols} for i in range(limit)],
            "row_count": limit,
            "page_size": limit,
            "has_more": False,
            "masked_columns": ["email"] if "email" in cols else [],
            "applied_row_filters": {"region": ["NA"]},
        }

    @table_app.post("/api/v1/admin/datasets/sync-permissions")
    async def table_sync_permissions(
        request: Request,
        response: Response,
        x_target_environment: str | None = Header(default=None),
        x_correlation_id: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        body = await request.json() if await request.body() else {}
        _check_env_and_record(
            state, "table_data_api", "sync_permissions", "datasets",
            x_target_environment, x_correlation_id, idempotency_key, response,
        )
        perms_map = body.get("permissions_by_dataset") or {}
        dry_run = bool(body.get("dry_run", False))
        changed = 0
        results = []
        for ds in state.datasets:
            ds_id = ds.get("dataset_id") or f"{ds.get('catalog')}.{ds.get('schema')}.{ds.get('table')}"
            if ds_id not in perms_map:
                continue
            next_groups = list(perms_map[ds_id])
            cur_groups = list(ds.get("allowed_entra_groups") or [])
            did_change = next_groups != cur_groups
            if did_change:
                changed += 1
                if not dry_run:
                    ds["allowed_entra_groups"] = next_groups
            results.append({"dataset_id": ds_id, "changed": did_change, "current_groups": next_groups})
        return {
            "synced_at": "2026-12-01T00:00:00Z",
            "dry_run": dry_run,
            "datasets_checked": len(results),
            "datasets_changed": changed,
            "total_groups_added": 0,
            "total_groups_removed": 0,
            "results": results,
        }

    return portal_app, dict_app, table_app


@pytest.fixture()
def console_env(tmp_path, monkeypatch):
    """Set isolated in-memory Redis + RO DuckDB snapshot path, dev mock auth, and ASGI downstream services."""
    snapshot_file = tmp_path / "admin_console_ro.duckdb"
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("SNAPSHOT_DB_PATH", str(snapshot_file))
    monkeypatch.setenv("ENVIRONMENTS_CONFIG", str(BASE_DIR / "environments.example.yaml"))
    reset_store(redis_client=InMemoryRedisClient(), snapshot_path=snapshot_file)
    reset_jwks_cache()
    clear_http_overrides()

    sim = DownstreamSimState(environment="development")
    portal_app, dict_app, table_app = build_downstream_apps(sim)

    register_service_transport("http://localhost:8000", httpx.ASGITransport(app=portal_app))
    register_service_transport("http://localhost:8080", httpx.ASGITransport(app=dict_app))
    register_service_transport("http://localhost:8090", httpx.ASGITransport(app=table_app))

    with TestClient(app) as client:
        yield client, sim

    clear_http_overrides()
    reset_store()
    reset_jwks_cache()


def seed_dead_letter(store, event_id: str, *, environment: str = "development") -> str:
    from platform_core.sync_worker import InMemoryWarehouseSink

    store.outbox.write_upsert(
        "console_audit_log", "event_id", {"event_id": event_id, "environment": environment},
    )
    worker = store.create_sync_worker(sink=InMemoryWarehouseSink(fail_pks={event_id}))
    for _ in range(3):
        worker.drain_once()
    return next(entry["dlq_id"] for entry in worker.inspect_dlq() if entry["pk_value"] == event_id)
