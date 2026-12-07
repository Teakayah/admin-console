"""End-to-end cross-app integration tests wiring all 4 real FastAPI apps in-process.

Uses ``httpx.ASGITransport`` and isolated temp databases (no TCP port binding required):
- Data Portal (``/Users/nicolasleclerc/github/dataportal``)
- Data Dictionary API (``/Users/nicolasleclerc/github/datadictionnary-joint-demo``)
- Table Data API (``/Users/nicolasleclerc/github/table-data-api``)
- Internal Admin Console (``/Users/nicolasleclerc/github/admin-console``)
"""
from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from src.auth import reset_jwks_cache
from src.config import DEFAULT_DARK_TOKENS, DEFAULT_LIGHT_TOKENS
from src.http_client import clear_http_overrides, register_service_transport
from src.main import app as console_app
from src.store import InMemoryRedisClient, reset_store

REPOS_ROOT = Path(__file__).resolve().parents[2]
PORTAL_REPO = REPOS_ROOT / "dataportal"
DICTIONARY_REPO = REPOS_ROOT / "datadictionnary-joint-demo"
TABLE_API_REPO = REPOS_ROOT / "table-data-api"
PLATFORM_CORE_SOURCE = REPOS_ROOT / "data-platform-common" / "packages" / "platform-core" / "src"


class _OutageSwitchTransport(httpx.AsyncBaseTransport):
    """Wrap a real ASGITransport with a toggleable outage simulation."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner
        self.unavailable = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.unavailable:
            raise httpx.ConnectError("Simulated service outage", request=request)
        return await self._inner.handle_async_request(request)


def _import_isolated_repo(
    repo_dir: Path, entry_module: str, *, runtime_modules: tuple[str, ...] = (),
) -> dict[str, ModuleType]:
    """Import ``entry_module`` from ``repo_dir`` without colliding with ``admin-console``'s ``src`` package."""
    saved_src: dict[str, ModuleType] = {
        name: mod
        for name, mod in list(sys.modules.items())
        if name == "src" or name.startswith("src.")
    }
    for name in saved_src:
        sys.modules.pop(name, None)

    repo_str = str(repo_dir)
    sys.path.insert(0, repo_str)
    try:
        importlib.invalidate_caches()
        importlib.import_module(entry_module)
        for module in runtime_modules:
            importlib.import_module(module)
        loaded = {
            name: mod
            for name, mod in sys.modules.items()
            if name == "src" or name.startswith("src.")
        }
        return loaded
    finally:
        if sys.path and sys.path[0] == repo_str:
            sys.path.pop(0)
        for name in [n for n in list(sys.modules) if n == "src" or n.startswith("src.")]:
            sys.modules.pop(name, None)
        sys.modules.update(saved_src)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def full_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Wire all 4 real FastAPI apps in-process with isolated temp DBs and ASGI transports."""
    if not (PORTAL_REPO.exists() and DICTIONARY_REPO.exists() and TABLE_API_REPO.exists()):
        pytest.skip("Sibling repositories not present in standalone checkout")
    if PLATFORM_CORE_SOURCE.is_dir():
        monkeypatch.syspath_prepend(str(PLATFORM_CORE_SOURCE))

    # Ensure dev mock auth across all 4 apps
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("DEMO_DATA", "true")
    monkeypatch.setenv("TENANT_ID", "test-tenant")
    monkeypatch.setenv("CLIENT_ID", "test-client")

    # Isolated storage paths per service
    portal_db = tmp_path / "portal.duckdb"
    dict_catalog_db = tmp_path / "dict_catalog.duckdb"
    dict_user_db = tmp_path / "dict_user.duckdb"
    table_snapshot = tmp_path / "table_data.duckdb"
    export_dir = tmp_path / "exports"
    console_snap = tmp_path / "admin_console_ro.duckdb"

    monkeypatch.setenv("USER_DATA_PATH", str(portal_db))
    monkeypatch.setenv("DUCKDB_PATH", str(dict_catalog_db))
    monkeypatch.setenv("DUCKDB_USER_DATA_PATH", str(dict_user_db))
    monkeypatch.setenv("SNAPSHOT_DB_PATH", str(console_snap))

    # Write an environments config pointing both development & staging to our ASGI URLs
    # so we can test both Console pre-dispatch 409 AND downstream real-app 409 mismatch.
    env_cfg_path = tmp_path / "environments.yaml"
    env_cfg_path.write_text(
        yaml.safe_dump(
            {
                "environments": {
                    "development": {
                        "label_en": "Development",
                        "label_fr": "Développement",
                        "portal_url": "http://portal.local",
                        "dictionary_api_url": "http://dictionary.local",
                        "table_data_api_url": "http://table-api.local",
                        "diagnostics_links": {
                            "portal": "http://portal.local/health/ready",
                            "dictionary_api": "http://dictionary.local/health/ready",
                            "table_data_api": "http://table-api.local/health/ready",
                        },
                        "allowed_roles": [
                            "operations_viewer",
                            "service_operator",
                            "brand_administrator",
                            "access_approver",
                            "admin",
                        ],
                    },
                    "staging": {
                        "label_en": "Staging",
                        "label_fr": "Préproduction",
                        "portal_url": "http://portal.local",
                        "dictionary_api_url": "http://dictionary.local",
                        "table_data_api_url": "http://table-api.local",
                        "allowed_roles": [
                            "operations_viewer",
                            "service_operator",
                            "brand_administrator",
                            "access_approver",
                            "admin",
                        ],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ENVIRONMENTS_CONFIG", str(env_cfg_path))

    # 1. Load real Data Portal FastAPI app
    portal_mods = _import_isolated_repo(PORTAL_REPO, "src.main")
    portal_db_mod = portal_mods["src.db"]
    portal_db_mod.reset_connections()
    # Initialize portal DuckDB schema & seed data with portal's own src modules active
    saved_src = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "src" or k.startswith("src.")}
    sys.modules.update(portal_mods)
    try:
        portal_runtime = portal_db_mod.get_runtime(str(portal_db))
    finally:
        for k in [n for n in list(sys.modules) if n == "src" or n.startswith("src.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_src)
    monkeypatch.setattr(portal_mods["src.services.demo_handoff"], "_redis", lambda: portal_runtime.redis)
    portal_app = portal_mods["src.main"].app

    # 2. Load real Data Dictionary FastAPI app
    write_behind_module = "src.db.write_behind"
    dict_mods = _import_isolated_repo(DICTIONARY_REPO, "src.api.main", runtime_modules=(write_behind_module,))
    monkeypatch.setitem(sys.modules, write_behind_module, dict_mods[write_behind_module])
    dict_admin_mod = dict_mods["src.api.routers.admin"]
    dict_admin_mod._ADMIN_AUDIT_EVENTS.clear()
    dict_admin_mod._IDEMPOTENCY_CACHE.clear()
    # Avoid cross-namespace lazy `from src.db...` lookups during concurrent gather
    monkeypatch.setattr(dict_admin_mod, "_get_user_data_reader", lambda: None)
    monkeypatch.setattr(dict_admin_mod, "_get_user_data_writer", lambda: None)
    dict_app = dict_mods["src.api.main"].app

    # 3. Load real Table Data API FastAPI app via factory
    monkeypatch.setenv("TABLE_DATA_API_FACTORY_ONLY", "1")
    table_mods = _import_isolated_repo(TABLE_API_REPO, "src.main")
    table_cfg_mod = table_mods["src.config"]
    table_settings = table_cfg_mod.Settings(
        environment="development",
        enable_mock_auth=True,
        warehouse_backend="synthetic",
        snapshot_path=str(table_snapshot),
        export_dir=str(export_dir),
        seed_default_policies=True,
        cursor_signing_secret="test-cross-app-cursor-secret-32-bytes!",
    )
    table_app = table_mods["src.main"].create_app(settings=table_settings, redis_client=InMemoryRedisClient())

    # 4. Wire Admin Console to the 3 real ASGI apps
    reset_store(redis_client=InMemoryRedisClient(), snapshot_path=console_snap)
    reset_jwks_cache()
    clear_http_overrides()

    portal_transport = _OutageSwitchTransport(httpx.ASGITransport(app=portal_app))
    dict_transport = _OutageSwitchTransport(httpx.ASGITransport(app=dict_app))
    table_transport = _OutageSwitchTransport(httpx.ASGITransport(app=table_app))

    register_service_transport("http://portal.local", portal_transport)
    register_service_transport("http://dictionary.local", dict_transport)
    register_service_transport("http://table-api.local", table_transport)

    with (
        TestClient(console_app) as console_client,
        TestClient(portal_app) as portal_client,
        TestClient(dict_app) as dict_client,
        TestClient(table_app) as table_client,
    ):
        yield {
            "console": console_client,
            "portal": portal_client,
            "dictionary": dict_client,
            "table_api": table_client,
            "transports": {
                "portal": portal_transport,
                "dictionary_api": dict_transport,
                "table_data_api": table_transport,
            },
        }

    clear_http_overrides()
    reset_store()
    reset_jwks_cache()
    portal_db_mod.reset_connections()
    dict_admin_mod._ADMIN_AUDIT_EVENTS.clear()
    dict_admin_mod._IDEMPOTENCY_CACHE.clear()


def test_console_reuses_only_the_admin_portal_demo_session(full_platform, tmp_path, monkeypatch):
    portal, console = full_platform["portal"], full_platform["console"]
    secret = tmp_path / "handoff-key"
    secret.write_text("local-test-key-for-demo-session-only", encoding="ascii")
    monkeypatch.setenv("DD_DEMO_HANDOFF_SECRET_FILE", str(secret))
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://portal.local")

    for persona, expected in [("finance", 401), ("admin", 200)]:
        assert portal.post("/api/v1/auth/mock-login", json={"persona": persona}).status_code == 200
        console.cookies.set("dd_portal_session", portal.cookies.get("dd_portal_session"))
        user = console.get("/api/v1/auth/me")
        assert user.status_code == expected

    assert user.json()["primary_role"] == "admin"
    csrf = user.json()["csrf_token"]
    assert console.post("/api/v1/auth/logout").status_code == 403
    assert console.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert console.get("/api/v1/auth/me").status_code == 401


def test_cross_app_scenario_1_and_2_live_aggregation_and_partial_outage(full_platform) -> None:
    """Scenarios 1 & 2: Aggregate live status across all 3 real apps and isolate partial outages."""
    console: TestClient = full_platform["console"]
    transports = full_platform["transports"]

    # Scenario 1: All 3 real services respond healthy
    overview = console.get("/api/v1/console/overview?env=development", headers=_auth("mock-ops-viewer"))
    assert overview.status_code == 200
    body = overview.json()
    assert body["overall_status"] == "healthy", body["services"]
    assert len(body["services"]) == 3

    by_svc = {panel["service"]: panel for panel in body["services"]}
    assert set(by_svc.keys()) == {"portal", "dictionary_api", "table_data_api"}
    for svc_name, panel in by_svc.items():
        assert panel["status"] == "healthy", f"{svc_name} was not healthy: {panel}"
        assert panel["stale"] is False
        assert panel["last_successful_at"] is not None

    assert by_svc["table_data_api"]["metrics"]["approved_datasets"] >= 1
    prior_table_ts = by_svc["table_data_api"]["last_successful_at"]

    # Scenario 2: Take Table Data API offline -> only that panel becomes unavailable with preserved timestamp
    transports["table_data_api"].unavailable = True
    degraded = console.get("/api/v1/console/overview?env=development", headers=_auth("mock-ops-viewer"))
    assert degraded.status_code == 200
    deg_body = degraded.json()
    assert deg_body["overall_status"] == "degraded"

    deg_by_svc = {panel["service"]: panel for panel in deg_body["services"]}
    assert deg_by_svc["portal"]["status"] == "healthy"
    assert deg_by_svc["portal"]["stale"] is False
    assert deg_by_svc["dictionary_api"]["status"] == "healthy"
    assert deg_by_svc["dictionary_api"]["stale"] is False

    assert deg_by_svc["table_data_api"]["status"] == "unavailable"
    assert deg_by_svc["table_data_api"]["stale"] is True
    assert deg_by_svc["table_data_api"]["last_successful_at"] == prior_table_ts

    # Restore Table Data API -> recovers to healthy
    transports["table_data_api"].unavailable = False
    recovered = console.get("/api/v1/console/overview?env=development", headers=_auth("mock-ops-viewer"))
    assert recovered.status_code == 200
    assert recovered.json()["overall_status"] == "healthy"


def test_cross_app_scenario_3_branding_lifecycle_and_audit_correlation(full_platform) -> None:
    """Scenario 3: brand_administrator previews, publishes, and restores branding with correlation IDs."""
    console: TestClient = full_platform["console"]
    portal: TestClient = full_platform["portal"]
    logo_bytes = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d4944415408d763f8ffffff7f0009fb03fd054345ca0000000049454e44ae426082"
    )
    logo_route = "/api/v1/console/brand/logo?env=development"
    logo_file = {"file": ("company.png", logo_bytes, "image/png")}
    logo_alt = {"alt_en": "Northstar Civic logo", "alt_fr": "Logo Northstar Civic"}
    upload_headers = {**_auth("mock-brand-admin"), "Idempotency-Key": "cross-app-logo-001"}
    assert console.post(logo_route, files=logo_file, data=logo_alt, headers=_auth("mock-ops-viewer")).status_code == 403
    assert console.post(
        logo_route, files=logo_file, data=logo_alt, headers={**upload_headers, "X-Target-Environment": "staging"},
    ).status_code == 409
    upload = console.post(logo_route, files=logo_file, data=logo_alt, headers=upload_headers)
    assert upload.status_code == 200
    logo_url = upload.json()["downstream_result"]["logo_url"]
    replay = console.post(logo_route, files=logo_file, data=logo_alt, headers=upload_headers)
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["downstream_result"]["logo_url"] == logo_url
    assert console.post(
        logo_route, files=logo_file, data={**logo_alt, "alt_en": "Different logo"}, headers=upload_headers,
    ).status_code == 409
    assert portal.get(logo_url).content == logo_bytes
    assert portal.get(logo_url).headers["X-Content-Type-Options"] == "nosniff"

    brand_payload = {
        "company_name": "Northstar Civic",
        "logo_url": logo_url,
        "logo_alt_en": "Northstar Civic logo",
        "logo_alt_fr": "Logo Northstar Civic",
        "default_theme_mode": "dark",
        "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
        "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    }

    # Preview via Console -> Portal
    prev = console.post(
        "/api/v1/console/brand/preview?env=development",
        json=brand_payload,
        headers={**_auth("mock-brand-admin"), "X-Correlation-ID": "cid-brand-prev"},
    )
    assert prev.status_code == 200
    assert prev.json()["downstream_result"]["valid"] is True

    # Publish v2 via Console -> Portal
    cid_pub = "cid-brand-pub-001"
    pub = console.post(
        "/api/v1/console/brand/publish?env=development",
        json=brand_payload,
        headers={**_auth("mock-brand-admin"), "X-Correlation-ID": cid_pub},
    )
    assert pub.status_code == 200
    assert pub.headers["X-Correlation-ID"] == cid_pub
    assert pub.json()["downstream_result"]["version"] == 2
    assert pub.json()["downstream_result"]["company_name"] == "Northstar Civic"

    # Portal public GET /api/v1/brand/active reflects published v2
    active_v2 = portal.get("/api/v1/brand/active")
    assert active_v2.status_code == 200
    assert active_v2.json()["version"] == 2
    assert active_v2.json()["company_name"] == "Northstar Civic"
    assert active_v2.json()["default_theme_mode"] == "dark"
    assert active_v2.json()["logo_url"] == logo_url

    # Restore v1 -> creates v3 with default editorial profile
    cid_res = "cid-brand-res-002"
    restored = console.post(
        "/api/v1/console/brand/restore/1?env=development",
        headers={**_auth("mock-brand-admin"), "X-Correlation-ID": cid_res},
    )
    assert restored.status_code == 200
    assert restored.headers["X-Correlation-ID"] == cid_res
    assert restored.json()["downstream_result"]["version"] == 3
    assert restored.json()["downstream_result"]["company_name"] == "Data Platform"

    active_v3 = portal.get("/api/v1/brand/active")
    assert active_v3.status_code == 200
    assert active_v3.json()["version"] == 3
    assert active_v3.json()["company_name"] == "Data Platform"

    # Verify matching X-Correlation-ID in both Console and Portal audit logs
    for cid, expected_portal_action in (
        (cid_pub, "brand_publish"),
        (cid_res, "brand_restore"),
    ):
        portal_audit = portal.get(
            f"/api/v1/admin/audit?correlation_id={cid}",
            headers=_auth("mock-ops-viewer"),
        )
        assert portal_audit.status_code == 200
        portal_evs = portal_audit.json()
        assert any(e["correlation_id"] == cid and e["action"] == expected_portal_action for e in portal_evs)

        unified_audit = console.get(
            f"/api/v1/console/audit?env=development&correlation_id={cid}",
            headers=_auth("mock-ops-viewer"),
        )
        assert unified_audit.status_code == 200
        services_seen = {e["service"] for e in unified_audit.json()["events"]}
        assert "admin-console" in services_seen
        assert "data-portal" in services_seen


def test_cross_app_scenario_4_access_approver_idempotency_and_correlation(full_platform) -> None:
    """Scenario 4: access_approver approves Portal access request and Table API dataset + workload."""
    console: TestClient = full_platform["console"]
    portal: TestClient = full_platform["portal"]
    table_api: TestClient = full_platform["table_api"]

    # Create a real discoverable Portal access request from a research analyst
    req_create = portal.post(
        "/api/v1/portal/access-requests",
        json={
            "asset_type": "workspace",
            "asset_id": "ws-finance-treasury",
            "justification": "Cross-app grant reconciliation verification",
        },
        headers=_auth("mock-research"),
    )
    assert req_create.status_code == 201
    request_id = req_create.json()["request_id"]

    # Approve via Admin Console with Idempotency-Key + X-Correlation-ID
    cid_req = "cid-approve-req-001"
    hdrs_req = {
        **_auth("mock-access-approver"),
        "X-Correlation-ID": cid_req,
        "Idempotency-Key": "idem-approve-req-001",
    }
    approve_1 = console.put(
        f"/api/v1/console/access-requests/{request_id}?env=development",
        json={"status": "approved", "grant_group": "finance_group"},
        headers=hdrs_req,
    )
    assert approve_1.status_code == 200
    assert approve_1.json()["idempotent_replay"] is False
    assert approve_1.json()["downstream_result"]["status"] == "approved"

    # Idempotent retry returns cached result without double-recording in Portal audit
    approve_2 = console.put(
        f"/api/v1/console/access-requests/{request_id}?env=development",
        json={"status": "approved", "grant_group": "finance_group"},
        headers=hdrs_req,
    )
    assert approve_2.status_code == 200
    assert approve_2.json()["idempotent_replay"] is True

    portal_req_audit = portal.get(
        f"/api/v1/admin/audit?correlation_id={cid_req}",
        headers=_auth("mock-ops-viewer"),
    ).json()
    assert len([e for e in portal_req_audit if e["action"] == "access_request_resolve"]) == 1

    # Approve a Table Data API dataset policy via Console with Idempotency-Key
    cid_ds = "cid-approve-ds-001"
    ds_payload = {
        "catalog": "prod_catalog",
        "schema": "analytics",
        "table": "kpi_summary",
        "classification": "internal",
        "allowed_columns": ["metric_id", "amount"],
        "max_page_size": 100,
        "export_enabled": True,
        "status": "approved",
    }
    hdrs_ds = {
        **_auth("mock-access-approver"),
        "X-Correlation-ID": cid_ds,
        "Idempotency-Key": "idem-approve-ds-001",
    }
    ds_1 = console.post("/api/v1/console/table-api/datasets?env=development", json=ds_payload, headers=hdrs_ds)
    assert ds_1.status_code == 200
    assert ds_1.json()["idempotent_replay"] is False
    assert ds_1.json()["downstream_result"]["dataset_id"] == "prod_catalog.analytics.kpi_summary"
    assert ds_1.json()["downstream_result"]["approval_status"] == "approved"

    ds_2 = console.post("/api/v1/console/table-api/datasets?env=development", json=ds_payload, headers=hdrs_ds)
    assert ds_2.status_code == 200
    assert ds_2.json()["idempotent_replay"] is True

    live_datasets = table_api.get("/api/v1/admin/datasets", headers=_auth("mock-ops-viewer")).json()
    assert any(
        d["dataset_id"] == "prod_catalog.analytics.kpi_summary" and d["approval_status"] == "approved"
        for d in live_datasets
    )

    # Register a Table Data API workload via Console with Idempotency-Key
    cid_wl = "cid-approve-wl-001"
    wl_payload = {
        "entra_app_id": "app-cross-001",
        "uc_principal": "sp_cross_analytics",
        "allowed_datasets": ["prod_catalog.analytics.kpi_summary"],
        "status": "active",
    }
    hdrs_wl = {
        **_auth("mock-access-approver"),
        "X-Correlation-ID": cid_wl,
        "Idempotency-Key": "idem-approve-wl-001",
    }
    wl_1 = console.post("/api/v1/console/table-api/workloads?env=development", json=wl_payload, headers=hdrs_wl)
    assert wl_1.status_code == 200
    assert wl_1.json()["idempotent_replay"] is False
    assert wl_1.json()["downstream_result"]["entra_app_id"] == "app-cross-001"

    wl_2 = console.post("/api/v1/console/table-api/workloads?env=development", json=wl_payload, headers=hdrs_wl)
    assert wl_2.status_code == 200
    assert wl_2.json()["idempotent_replay"] is True

    live_workloads = table_api.get("/api/v1/admin/workloads", headers=_auth("mock-ops-viewer")).json()
    assert any(w["entra_app_id"] == "app-cross-001" for w in live_workloads)

    # Verify audit correlation across Console + Table Data API
    for cid in (cid_ds, cid_wl):
        audit_resp = console.get(
            f"/api/v1/console/audit?env=development&correlation_id={cid}",
            headers=_auth("mock-ops-viewer"),
        )
        assert audit_resp.status_code == 200
        services_seen = {e["service"] for e in audit_resp.json()["events"]}
        assert "admin-console" in services_seen
        assert "table-data-api" in services_seen


def test_cross_app_scenario_5_service_operator_actions(full_platform) -> None:
    """Scenario 5: service_operator triggers Portal PBI sync, Dictionary cache flush, and Table API export cancel."""
    console: TestClient = full_platform["console"]
    table_api: TestClient = full_platform["table_api"]

    # Enqueue a real export job on Table Data API as finance user
    exp_resp = table_api.post(
        "/api/v1/exports",
        json={"catalog": "prod_catalog", "schema": "finance", "table": "gl_transactions", "format": "jsonl"},
        headers=_auth("mock-human-finance"),
    )
    assert exp_resp.status_code == 202
    job_id = exp_resp.json()["job_id"]

    # 1. Portal PBI sync
    cid_pbi = "cid-op-pbi-001"
    r_pbi = console.post(
        "/api/v1/console/actions/portal/pbi-sync?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": cid_pbi},
    )
    assert r_pbi.status_code == 200
    assert r_pbi.headers["X-Correlation-ID"] == cid_pbi
    assert r_pbi.json()["outcome"] == "success"

    # 2. Dictionary groups cache flush
    cid_flush = "cid-op-flush-001"
    r_flush = console.post(
        "/api/v1/console/actions/dictionary/groups-cache/flush?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": cid_flush},
    )
    assert r_flush.status_code == 200
    assert r_flush.headers["X-Correlation-ID"] == cid_flush
    assert r_flush.json()["downstream_result"]["status"] == "flushed"

    # 3. Cancel Table Data API export job
    cid_cancel = "cid-op-cancel-001"
    r_cancel = console.post(
        f"/api/v1/console/actions/table-api/exports/{job_id}/cancel?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": cid_cancel},
    )
    assert r_cancel.status_code == 200
    assert r_cancel.headers["X-Correlation-ID"] == cid_cancel
    assert r_cancel.json()["downstream_result"]["status"] == "cancelled"

    # Verify correlated audit events across all 3 downstream services + admin-console
    for cid, expected_downstream in (
        (cid_pbi, "data-portal"),
        (cid_flush, "data-dictionary"),
        (cid_cancel, "table-data-api"),
    ):
        audit_resp = console.get(
            f"/api/v1/console/audit?env=development&correlation_id={cid}",
            headers=_auth("mock-ops-viewer"),
        )
        assert audit_resp.status_code == 200
        services_seen = {e["service"] for e in audit_resp.json()["events"]}
        assert "admin-console" in services_seen
        assert expected_downstream in services_seen


def test_cross_app_scenario_6_viewer_denied_and_wrong_env_409(full_platform) -> None:
    """Scenario 6: operations_viewer gets 403 on all writes; wrong-environment writes return 409."""
    console: TestClient = full_platform["console"]
    viewer_hdrs = _auth("mock-ops-viewer")

    brand_body = {
        "company_name": "Denied Brand",
        "logo_url": "/logo-mark.svg",
        "logo_alt_en": "Denied",
        "logo_alt_fr": "Refusé",
        "default_theme_mode": "light",
        "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
        "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    }
    write_requests: list[tuple[str, str, dict[str, Any] | None]] = [
        ("POST", "/api/v1/console/actions/portal/pbi-sync?env=development", None),
        ("POST", "/api/v1/console/actions/dictionary/sync?env=development", None),
        ("POST", "/api/v1/console/actions/dictionary/sync/retry/job-1?env=development", None),
        ("POST", "/api/v1/console/actions/dictionary/groups-cache/flush?env=development", None),
        ("POST", "/api/v1/console/actions/table-api/exports/exp-1/cancel?env=development", None),
        ("POST", "/api/v1/console/brand/preview?env=development", brand_body),
        ("POST", "/api/v1/console/brand/publish?env=development", brand_body),
        ("POST", "/api/v1/console/brand/restore/1?env=development", None),
        ("POST", "/api/v1/console/brand/reset?env=development", None),
        ("PUT", "/api/v1/console/access-requests/req-1?env=development", {"status": "approved"}),
        (
            "POST",
            "/api/v1/console/table-api/datasets?env=development",
            {"catalog": "main", "schema": "finance", "table": "t1"},
        ),
        (
            "POST",
            "/api/v1/console/table-api/workloads?env=development",
            {"entra_app_id": "app-x", "uc_principal": "sp_x"},
        ),
        ("PUT", "/api/v1/console/table-api/quotas?env=development", {"warehouse_max_concurrency": 10}),
    ]
    for method, url, payload in write_requests:
        resp = console.request(method, url, json=payload, headers=viewer_hdrs)
        assert resp.status_code == 403, f"Expected 403 for operations_viewer on {method} {url}, got {resp.status_code}"

    # Wrong-environment write 1: Console pre-dispatch guard (query env != X-Target-Environment) -> 409
    r_pre_409 = console.post(
        "/api/v1/console/actions/portal/pbi-sync?env=development",
        headers={**_auth("mock-service-operator"), "X-Target-Environment": "staging"},
    )
    assert r_pre_409.status_code == 409

    # Wrong-environment write 2: Downstream real services (running in development) reject staging -> 409
    for svc_path, token, payload in (
        ("/api/v1/console/actions/portal/pbi-sync?env=staging", "mock-service-operator", None),
        ("/api/v1/console/actions/dictionary/groups-cache/flush?env=staging", "mock-service-operator", None),
        ("/api/v1/console/actions/table-api/exports/exp-missing/cancel?env=staging", "mock-service-operator", None),
        ("/api/v1/console/brand/reset?env=staging", "mock-brand-admin", None),
        (
            "/api/v1/console/table-api/quotas?env=staging",
            "mock-access-approver",
            {"warehouse_max_concurrency": 15},
        ),
    ):
        r_down_409 = console.post(svc_path, json=payload, headers=_auth(token)) if "quotas" not in svc_path else console.put(svc_path, json=payload, headers=_auth(token))
        assert r_down_409.status_code == 409, f"Expected 409 from downstream on {svc_path}, got {r_down_409.status_code}: {r_down_409.text}"


@pytest.fixture(params=["memory", "redis"])
def cross_app_redis(request):
    """Use one backend for every application, as in the joint deployment."""
    if request.param == "memory":
        yield InMemoryRedisClient()
        return

    from platform_core.redis_client import LiveRedisClient, RedisError

    binary = os.environ.get("REDIS_SERVER_BIN") or shutil.which("redis-server")
    if binary is None:
        pytest.skip("Install redis-server to run the shared Redis deployment test.")
    with tempfile.TemporaryDirectory(prefix="phase47-redis-", dir="/tmp") as directory:
        socket = Path(directory) / "redis.sock"
        with subprocess.Popen(
            [binary, "--port", "0", "--unixsocket", str(socket), "--unixsocketperm", "700", "--dir", directory],
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
        ) as process:
            redis = LiveRedisClient(f"unix://{socket}")
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        if redis.ping():
                            break
                    except RedisError:
                        time.sleep(0.05)
                else:
                    pytest.fail("Disposable Redis server did not start.")
                yield redis
            finally:
                redis.raw_client.close()
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)


def test_cross_app_multi_replica_write_behind_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cross_app_redis,
) -> None:
    """Verify full multi-replica write-behind round-trip across all 4 standardized apps.

    For each app: write on Replica 1 -> instant merged read on Replica 2 (Redis overlay + RO DuckDB) ->
    PlatformSyncWorker drains stream:pending_sync to InMemoryWarehouseSink -> XACK clears PEL ->
    RO DuckDB snapshot rebuild -> Redis overlay pruned -> Replica 2 reloads stale snapshot ->
    fresh pod with empty Redis rehydrates cleanly from RO DuckDB snapshot.
    """
    if not (PORTAL_REPO.exists() and DICTIONARY_REPO.exists() and TABLE_API_REPO.exists()):
        pytest.skip("Sibling repositories not present in standalone checkout")
    if PLATFORM_CORE_SOURCE.is_dir():
        monkeypatch.syspath_prepend(str(PLATFORM_CORE_SOURCE))

    from platform_core.admin import AUDIT_TABLE_NAME as PLATFORM_AUDIT_TABLE, AdminAuditStore
    from platform_core.db import ReadOnlyDuckDBManager, build_snapshot_db
    from platform_core.outbox import SnapshotOutOfDate, WriteBehindStore
    from platform_core.preferences import THEME_PREFERENCES_TABLE, ThemePreferenceStore
    from platform_core.sync_worker import InMemoryWarehouseSink, PlatformSyncWorker
    from src.store import AUDIT_TABLE_NAME, DURABLE_TABLES as AC_DURABLE_TABLES, StateStore

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("DEMO_DATA", "true")
    monkeypatch.setenv("TENANT_ID", "test-tenant")
    monkeypatch.setenv("CLIENT_ID", "test-client")

    # ------------------------------------------------------------------
    # 1. Admin Console: Replica 1 ASGI write -> Replica 2 merged read ->
    #    PlatformSyncWorker drain + XACK -> RO DuckDB rebuild + prune -> fresh pod
    # ------------------------------------------------------------------
    ac_redis = cross_app_redis
    ac_snap = tmp_path / "ac_ro.duckdb"
    ac_sink = InMemoryWarehouseSink()
    build_snapshot_db(
        ac_snap,
        {AUDIT_TABLE_NAME: [], THEME_PREFERENCES_TABLE: []},
        "2026-12-01T10:00:00+00:00",
        generation=0,
    )
    ac_store_1 = reset_store(redis_client=ac_redis, snapshot_path=ac_snap)
    assert ac_store_1 is not None
    ac_store_2 = StateStore(redis_client=ac_redis, snapshot_path=ac_snap)
    reset_jwks_cache()
    clear_http_overrides()

    # Minimal healthy portal transport so the Console action writes an audited event cleanly
    from fastapi import FastAPI as _FastAPI
    _mini_portal = _FastAPI()

    @_mini_portal.post("/api/v1/admin/pbi-sync")
    def _mini_pbi_sync():
        return {"status": "triggered", "job_id": "pbi-mr-1"}

    register_service_transport("http://portal.local", httpx.ASGITransport(app=_mini_portal))
    env_cfg = tmp_path / "envs_mr.yaml"
    env_cfg.write_text(
        yaml.safe_dump(
            {
                "environments": {
                    "development": {
                        "label_en": "Development",
                        "label_fr": "Développement",
                        "portal_url": "http://portal.local",
                        "dictionary_api_url": "http://dictionary.local",
                        "table_data_api_url": "http://table-api.local",
                        "allowed_roles": ["service_operator", "admin"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ENVIRONMENTS_CONFIG", str(env_cfg))

    try:
        with TestClient(console_app) as c1:
            r_ac = c1.post(
                "/api/v1/console/actions/portal/pbi-sync?env=development",
                headers={**_auth("mock-service-operator"), "X-Correlation-ID": "cid-mr-ac"},
            )
            assert r_ac.status_code == 200
        ThemePreferenceStore(ac_store_1.outbox, ac_store_1.db_manager, principal_id="oid-mr-1").save("dark")

        # Instant merged read on Replica 2 (from Redis overlay while RO DuckDB is still empty)
        assert ac_store_2.db_manager.read_table(AUDIT_TABLE_NAME) == []
        rep2_events = ac_store_2.list_audit_events(correlation_id="cid-mr-ac")
        assert len(rep2_events) == 1
        assert rep2_events[0]["action"] == "portal.pbi_sync"
        assert ThemePreferenceStore(ac_store_2.outbox, ac_store_2.db_manager, principal_id="oid-mr-1").load() == "dark"

        # PlatformSyncWorker drains stream:pending_sync to warehouse + XACK
        ac_worker = ac_store_1.create_sync_worker(sink=ac_sink, consumer_name="ac-worker-mr")
        ac_drain = ac_worker.drain_once(count=50)
        assert ac_drain.acked == 2
        assert ac_drain.dlq == 0
        # PEL is empty after XACK
        assert not any(entries for _, entries in ac_redis.xreadgroup(
            "admin-console-sync-workers", "ac-worker-mr", {ac_store_1.outbox.stream_name: "0"}, count=10
        ))
        assert len(ac_sink.fetch_table_rows(AUDIT_TABLE_NAME)) == 1
        assert len(ac_sink.fetch_table_rows(THEME_PREFERENCES_TABLE)) == 1

        # RO DuckDB snapshot rebuild + Redis overlay pruned
        ac_rebuild = ac_worker.rebuild_ro_snapshot(ac_snap, AC_DURABLE_TABLES, duckdb_manager=ac_store_1.db_manager)
        assert ac_rebuild.generation >= 1
        assert ac_rebuild.pruned_counts[AUDIT_TABLE_NAME] == 1
        assert ac_rebuild.pruned_counts[THEME_PREFERENCES_TABLE] == 1
        assert ac_redis.hgetall(ac_store_1.outbox.overlay_key(AUDIT_TABLE_NAME)) == {}
        assert ac_redis.hgetall(ac_store_1.outbox.overlay_key(THEME_PREFERENCES_TABLE)) == {}

        # Replica 2 detects stale generation -> auto-reloads RO snapshot -> reads durable data
        assert len(ac_store_2.list_audit_events(correlation_id="cid-mr-ac")) == 1

        # Fresh pod with brand-new empty Redis rehydrates cleanly from RO DuckDB snapshot
        ac_fresh = StateStore(redis_client=InMemoryRedisClient(), snapshot_path=ac_snap)
        try:
            assert len(ac_fresh.list_audit_events(correlation_id="cid-mr-ac")) == 1
            assert ThemePreferenceStore(ac_fresh.outbox, ac_fresh.db_manager, principal_id="oid-mr-1").load() == "dark"
        finally:
            ac_fresh.close()
    finally:
        clear_http_overrides()
        ac_store_2.close()
        reset_store()
        reset_jwks_cache()

    # ------------------------------------------------------------------
    # 2. Table Data API: Replica 1 ASGI write -> Replica 2 ASGI read ->
    #    PlatformSyncWorker drain + XACK -> RO DuckDB rebuild + prune -> fresh pod
    # ------------------------------------------------------------------
    monkeypatch.setenv("TABLE_DATA_API_FACTORY_ONLY", "1")
    table_mods = _import_isolated_repo(TABLE_API_REPO, "src.main")
    table_cfg_mod = table_mods["src.config"]
    table_store_mod = table_mods["src.store"]
    table_redis = cross_app_redis
    table_snap = tmp_path / "table_mr.duckdb"
    table_sink = InMemoryWarehouseSink()
    table_settings = table_cfg_mod.Settings(
        environment="development",
        enable_mock_auth=True,
        warehouse_backend="synthetic",
        snapshot_path=str(table_snap),
        export_dir=str(tmp_path / "table_exports"),
        seed_default_policies=True,
        cursor_signing_secret="test-cross-app-cursor-secret-32-bytes!",
    )
    table_store_1 = table_store_mod.StateStore(
        redis_client=table_redis,
        snapshot_path=table_snap,
        warehouse_sink=table_sink,
        environment="development",
        seed_defaults=True,
    )
    table_worker = table_store_1.build_sync_worker(sink=table_sink, consumer_name="tda-worker-mr")
    assert table_worker.drain_once(count=100).acked > 0
    init_rebuild = table_worker.rebuild_ro_snapshot(
        table_snap, table_store_mod.DURABLE_TABLES, duckdb_manager=table_store_1.db_manager
    )
    assert init_rebuild.generation >= 1

    table_store_2 = table_store_mod.StateStore(
        redis_client=table_redis,
        snapshot_path=table_snap,
        warehouse_sink=table_sink,
        environment="development",
        seed_defaults=False,
    )
    table_app_1 = table_mods["src.main"].create_app(settings=table_settings, store=table_store_1)
    table_app_2 = table_mods["src.main"].create_app(settings=table_settings, store=table_store_2)
    try:
        with TestClient(table_app_1) as t1, TestClient(table_app_2) as t2:
            up = t1.post(
                "/api/v1/admin/datasets",
                json={
                    "catalog": "prod_catalog",
                    "schema": "ops",
                    "table": "replica_roundtrip",
                    "classification": "internal",
                    "allowed_columns": ["id", "metric"],
                    "max_page_size": 100,
                    "export_enabled": True,
                    "status": "approved",
                },
                headers={**_auth("mock-access-approver"), "X-Target-Environment": "development"},
            )
            assert up.status_code == 201

            # Instant merged read on Replica 2 via HTTP before worker runs
            ds_r2 = t2.get("/api/v1/admin/datasets", headers=_auth("mock-ops-viewer")).json()
            assert any(d["dataset_id"] == "prod_catalog.ops.replica_roundtrip" for d in ds_r2)

            # Drain + XACK + rebuild RO DuckDB + prune overlay
            t_drain = table_worker.drain_once(count=100)
            assert t_drain.acked >= 1
            assert t_drain.dlq == 0
            assert not any(entries for _, entries in table_redis.xreadgroup(
                "platform-sync-workers", "tda-worker-mr", {table_store_1.outbox.stream_name: "0"}, count=10
            ))
            t_rebuild = table_worker.rebuild_ro_snapshot(
                table_snap, table_store_mod.DURABLE_TABLES, duckdb_manager=table_store_1.db_manager
            )
            assert t_rebuild.generation >= 2
            assert table_redis.hgetall(table_store_1.outbox.overlay_key("dataset_policies")) == {}

            # Replica 2 auto-reloads SnapshotOutOfDate and serves dataset from rebuilt RO DuckDB
            ds_r2_after = t2.get("/api/v1/admin/datasets", headers=_auth("mock-ops-viewer")).json()
            assert any(d["dataset_id"] == "prod_catalog.ops.replica_roundtrip" for d in ds_r2_after)

        # Fresh pod rehydrates from RO DuckDB with empty Redis
        fresh_table_store = table_store_mod.StateStore(
            redis_client=InMemoryRedisClient(),
            snapshot_path=table_snap,
            environment="development",
            seed_defaults=False,
        )
        try:
            loaded = fresh_table_store.get_dataset_policy("prod_catalog.ops.replica_roundtrip")
            assert loaded is not None and loaded["allowed_columns"] == ["id", "metric"]
        finally:
            fresh_table_store.close()
    finally:
        table_store_1.close()
        table_store_2.close()

    # ------------------------------------------------------------------
    # 3. Data Portal: Replica 1 ASGI write -> Replica 2 merged read ->
    #    PlatformSyncWorker drain + XACK -> RO DuckDB rebuild + prune -> fresh pod
    # ------------------------------------------------------------------
    portal_snap = tmp_path / "portal_mr.duckdb"
    monkeypatch.setenv("USER_DATA_PATH", str(portal_snap))
    portal_mods = _import_isolated_repo(PORTAL_REPO, "src.main")
    portal_db_mod = portal_mods["src.db"]
    portal_db_mod.reset_connections()
    monkeypatch.setattr(portal_db_mod, "get_redis_client", lambda *_args, **_kwargs: cross_app_redis)
    saved_src = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "src" or k.startswith("src.")}
    sys.modules.update(portal_mods)
    try:
        portal_rt = portal_db_mod.get_runtime(str(portal_snap))
        if portal_rt.sync_worker is None:
            assert not portal_snap.exists()
            portal_db_mod.drain_and_rebuild_snapshot()
    finally:
        for k in [n for n in list(sys.modules) if n == "src" or n.startswith("src.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_src)
    portal_app = portal_mods["src.main"].app
    portal_rep2_ro = ReadOnlyDuckDBManager(portal_snap)
    portal_rep2_outbox = WriteBehindStore(
        portal_rt.redis, stream_name=portal_rt.outbox.stream_name,
        overlay_prefix="portal:overlay", epoch_key="portal:cache_epoch",
    )
    try:
        with TestClient(portal_app) as p1:
            req_resp = p1.post(
                "/api/v1/portal/access-requests",
                json={
                    "asset_type": "workspace",
                    "asset_id": "ws-finance-treasury",
                    "justification": "Multi-replica roundtrip check",
                },
                headers=_auth("mock-research"),
            )
            assert req_resp.status_code == 201
            req_id = req_resp.json()["request_id"]

            # Replica 2 merged read sees the new access request immediately from Redis overlay
            base_r2, gen_r2 = portal_rep2_ro.read_table_with_generation("access_requests")
            merged_r2 = portal_rep2_outbox.read_merged(
                "access_requests", base_r2, "request_id", snapshot_generation=gen_r2
            )
            assert any(r["request_id"] == req_id for r in merged_r2)

            # Drain + XACK + rebuild RO DuckDB + prune overlay
            p_drain = portal_rt.sync_worker.drain_once(count=500)
            assert p_drain.acked >= 1
            assert p_drain.dlq == 0
            assert not any(entries for _, entries in portal_rt.redis.xreadgroup(
                "portal-sync-workers", "portal-sync-worker-1", {portal_rt.outbox.stream_name: "0"}, count=10
            ))
            if isinstance(portal_rt.sink, InMemoryWarehouseSink):
                for tbl in portal_db_mod.DEMO_UC_TABLES:
                    portal_rt.sink.tables.setdefault(tbl, {})
            p_rebuild = portal_rt.sync_worker.rebuild_ro_snapshot(
                portal_snap, portal_db_mod.ALL_SNAPSHOT_TABLES, duckdb_manager=portal_rt.ro_db
            )
            assert p_rebuild.generation >= 1
            assert portal_rt.redis.hgetall(portal_rt.outbox.overlay_key("access_requests")) == {}

            # Stale Replica 2 catches SnapshotOutOfDate -> swaps snapshot -> reads from RO DuckDB
            stale_base, stale_gen = portal_rep2_ro.read_table_with_generation("access_requests")
            with pytest.raises(SnapshotOutOfDate):
                portal_rep2_outbox.read_merged(
                    "access_requests", stale_base, "request_id", snapshot_generation=stale_gen
                )
            portal_rep2_ro.swap_snapshot(portal_snap)
            fresh_base, fresh_gen = portal_rep2_ro.read_table_with_generation("access_requests")
            assert any(
                r["request_id"] == req_id
                for r in portal_rep2_outbox.read_merged(
                    "access_requests", fresh_base, "request_id", snapshot_generation=fresh_gen
                )
            )

            # Also verify Portal HTTP GET /api/v1/admin/audit auto-swaps and succeeds
            audit_get = p1.get("/api/v1/admin/audit", headers=_auth("mock-ops-viewer"))
            assert audit_get.status_code == 200

        # Fresh pod rehydrates cleanly with empty Redis
        portal_fresh_ro = ReadOnlyDuckDBManager(portal_snap)
        try:
            assert any(r["request_id"] == req_id for r in portal_fresh_ro.read_table("access_requests"))
        finally:
            portal_fresh_ro.close()
    finally:
        portal_rep2_ro.close()
        portal_db_mod.reset_connections()

    # ------------------------------------------------------------------
    # 4. Data Dictionary: Replica 1 ASGI write -> Replica 2 merged read ->
    #    PlatformSyncWorker drain + XACK -> RO DuckDB rebuild + prune -> fresh pod
    # ------------------------------------------------------------------
    monkeypatch.setenv("WRITE_BEHIND_ENABLED", "true")
    dict_wb_mod_name = "src.db.write_behind"
    dict_mods = _import_isolated_repo(DICTIONARY_REPO, "src.api.main", runtime_modules=(dict_wb_mod_name,))
    monkeypatch.setitem(sys.modules, dict_wb_mod_name, dict_mods[dict_wb_mod_name])
    dict_wb_mod = dict_mods[dict_wb_mod_name]
    dict_admin_mod = dict_mods["src.api.routers.admin"]
    dict_admin_mod.reset_admin_state()
    monkeypatch.setattr(dict_admin_mod, "_get_user_data_reader", lambda: None)
    monkeypatch.setattr(dict_admin_mod, "_get_user_data_writer", lambda: None)

    dict_redis = cross_app_redis
    dict_snap = tmp_path / "dict_mr.duckdb"
    dict_tables = dict_wb_mod.DURABLE_TABLES
    build_snapshot_db(
        dict_snap,
        {tbl: [] for tbl in dict_tables},
        "2026-12-01T10:00:00+00:00",
        generation=0,
    )
    dict_rt_1 = dict_wb_mod.DictionaryWriteBehindRuntime(redis_client=dict_redis, snapshot_path=dict_snap)
    dict_rt_2 = dict_wb_mod.DictionaryWriteBehindRuntime(redis_client=dict_redis, snapshot_path=dict_snap)
    dict_wb_mod.set_write_behind_runtime(dict_rt_1)
    dict_sink = InMemoryWarehouseSink()
    dict_worker = PlatformSyncWorker(
        redis_client=dict_redis,
        sink=dict_sink,
        outbox=dict_rt_1.outbox,
        stream_name=dict_rt_1.outbox.stream_name,
        group_name="dd-sync-workers",
        consumer_name="dd-worker-mr",
    )
    dict_app = dict_mods["src.api.main"].app
    try:
        with TestClient(dict_app) as d1:
            flush_resp = d1.post(
                "/api/v1/admin/groups-cache/flush",
                headers={
                    **_auth("mock-service-operator"),
                    "X-Target-Environment": "development",
                    "X-Correlation-ID": "cid-mr-dict",
                },
            )
            assert flush_resp.status_code == 200
        dict_rt_1.upsert(
            "table_metadata_overrides",
            {
                "table_full_name": "main.finance.gl",
                "description": "General ledger balances",
                "steward_email": "steward@research-org.ca",
                "updated_by": "steward@research-org.ca",
                "updated_at": "2026-12-01T10:05:00+00:00",
            },
            actor="steward@research-org.ca",
            correlation_id="cid-mr-dict",
        )

        # Replica 2 reads merged state immediately from Redis overlay
        rep2_ovr = dict_rt_2.read_merged("table_metadata_overrides")
        assert len(rep2_ovr) == 1
        assert rep2_ovr[0]["description"] == "General ledger balances"
        rep2_audit = AdminAuditStore(dict_rt_2.outbox, db_manager=dict_rt_2.snapshot).list_events(
            correlation_id="cid-mr-dict"
        )
        assert len(rep2_audit) == 1

        # Drain + XACK + rebuild RO DuckDB + prune overlay
        d_drain = dict_worker.drain_once(count=50)
        assert d_drain.acked == 2
        assert d_drain.dlq == 0
        assert not any(entries for _, entries in dict_redis.xreadgroup(
            "dd-sync-workers", "dd-worker-mr", {dict_rt_1.outbox.stream_name: "0"}, count=10
        ))
        d_rebuild = dict_worker.rebuild_ro_snapshot(dict_snap, dict_tables, duckdb_manager=dict_rt_1.snapshot)
        assert d_rebuild.generation >= 1
        assert dict_redis.hgetall(dict_rt_1.outbox.overlay_key("table_metadata_overrides")) == {}
        assert dict_redis.hgetall(dict_rt_1.outbox.overlay_key(PLATFORM_AUDIT_TABLE)) == {}

        # Replica 2 catches SnapshotOutOfDate and reloads snapshot cleanly
        assert len(dict_rt_2.read_merged("table_metadata_overrides")) == 1
        dict_wb_mod.set_write_behind_runtime(dict_rt_2)
        with TestClient(dict_app) as d2:
            d2_audit = d2.get(
                "/api/v1/admin/audit?correlation_id=cid-mr-dict",
                headers=_auth("mock-ops-viewer"),
            )
            assert d2_audit.status_code == 200
            assert any(e["correlation_id"] == "cid-mr-dict" for e in d2_audit.json())

        # Fresh pod rehydrates cleanly from RO DuckDB snapshot with empty Redis
        dict_fresh = dict_wb_mod.DictionaryWriteBehindRuntime(
            redis_client=InMemoryRedisClient(), snapshot_path=dict_snap
        )
        try:
            assert len(dict_fresh.read_merged("table_metadata_overrides")) == 1
            fresh_events = AdminAuditStore(dict_fresh.outbox, db_manager=dict_fresh.snapshot).list_events(
                correlation_id="cid-mr-dict"
            )
            assert len(fresh_events) == 1
        finally:
            dict_fresh.snapshot.close()
    finally:
        dict_rt_1.snapshot.close()
        dict_rt_2.snapshot.close()
        dict_wb_mod.reset_write_behind_runtime()
        dict_admin_mod.reset_admin_state()
