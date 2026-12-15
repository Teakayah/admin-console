"""Tests for 409 environment mismatch, Idempotency-Key, X-Correlation-ID, and action proxies."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx

from src import auth as console_auth
from src.config import EnvironmentConfig
from src.config import DEFAULT_DARK_TOKENS, DEFAULT_LIGHT_TOKENS
from src.http_client import set_http_client_factory
from src import platform_auth
from src.services import dispatcher


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_shared_session_delegates_only_with_the_target_environment_role(console_env, monkeypatch):
    client, _ = console_env
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("PLATFORM_AUTH_ENABLED", "true")
    scope = "api://portal-staging/Portal.Access"
    requests = []

    def acquire(session_id, scopes, *, expected_oid):
        assert (session_id, scopes, expected_oid) == ("fixture", (scope,), "operator")
        return {"access_token": "fixture-portal-token"}

    async def groups(record):
        return ["staging-operators"]

    auth = SimpleNamespace(
        session_cookie="fixture-session", groups=groups, manager=SimpleNamespace(
            get_session=lambda _: {
                "oid": "operator", "email": "operator@example.test", "name": "Operator",
                "roles": ["service_operator"], "groups": [],
            },
            verify_csrf_token=lambda _, value: value == "fixture-csrf", acquire_token_silent=acquire,
        ),
    )
    monkeypatch.setattr(console_auth, "browser_auth", lambda: auth)
    monkeypatch.setattr(platform_auth, "browser_auth", lambda: auth)
    envs = {
        name: EnvironmentConfig(
            name, name, name, "https://portal.test", "https://dictionary.test", "https://table-api.test",
            role_groups={"service_operator": frozenset({f"{name}-operators"})},
            delegated_scopes={"portal": scope},
        )
        for name in ("staging", "production")
    }
    monkeypatch.setattr(dispatcher, "get_environment_config", envs.get)

    def receive(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "started"})

    set_http_client_factory(
        lambda timeout: httpx.AsyncClient(
            base_url="https://portal.test", transport=httpx.MockTransport(receive), timeout=timeout,
        )
    )
    client.cookies.set("fixture-session", "fixture")
    headers = {"X-CSRF-Token": "fixture-csrf"}
    assert client.post("/api/v1/console/actions/portal/pbi-sync?env=staging", headers=headers).status_code == 200
    assert client.post("/api/v1/console/actions/portal/pbi-sync?env=production", headers=headers).status_code == 403
    assert len(requests) == 1
    assert requests[0].headers["Authorization"] == "Bearer fixture-portal-token"
    assert requests[0].headers["X-Target-Environment"] == "staging"


def test_wrong_environment_returns_409_before_and_after_dispatch(console_env):
    client, sim = console_env

    # 1. Mismatched query env vs X-Target-Environment header -> 409 in Console BEFORE dispatch
    resp = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=staging",
        headers={**_auth("mock-service-operator"), "X-Target-Environment": "production"},
    )
    assert resp.status_code == 409
    assert sim.call_counts.get("pbi_sync", 0) == 0

    # 2. Unknown target env -> 409
    unknown = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=sandbox",
        headers=_auth("mock-service-operator"),
    )
    assert unknown.status_code == 409

    # 3. Downstream rejects mismatched environment -> Console surfaces 409 and records conflict audit
    sim.environment = "staging"  # downstream expects staging while Console targets development
    downstream_409 = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": "corr-env-409"},
    )
    assert downstream_409.status_code == 409

    audit = client.get(
        "/api/v1/console/audit?env=development&correlation_id=corr-env-409",
        headers=_auth("mock-ops-viewer"),
    )
    assert audit.status_code == 200
    assert any(ev["outcome"] == "conflict" for ev in audit.json()["events"])


def test_idempotency_key_deduplicates_retries_and_rejects_payload_reuse(console_env):
    client, sim = console_env

    headers = {
        **_auth("mock-service-operator"),
        "Idempotency-Key": "idem-dict-sync-001",
        "X-Correlation-ID": "corr-idem-1",
    }
    first = client.post("/api/v1/console/actions/dictionary/sync?env=development", headers=headers)
    assert first.status_code == 200
    assert first.json()["idempotent_replay"] is False
    assert first.json()["downstream_result"]["job_id"] == "job-101"
    assert sim.call_counts.get("dict_sync") == 1

    # Second call with same Idempotency-Key returns cached result WITHOUT re-hitting downstream
    second = client.post(
        "/api/v1/console/actions/dictionary/sync?env=development",
        headers={**_auth("mock-service-operator"), "Idempotency-Key": "idem-dict-sync-001"},
    )
    assert second.status_code == 200
    assert second.json()["idempotent_replay"] is True
    assert second.json()["downstream_result"]["job_id"] == "job-101"
    assert sim.call_counts.get("dict_sync") == 1

    # Reusing same Idempotency-Key with a DIFFERENT payload -> 409 Conflict
    conflict = client.post(
        "/api/v1/console/actions/dictionary/sync?env=development",
        headers=headers,
        json={"full_refresh": True},
    )
    assert conflict.status_code == 409


def test_correlation_id_echoed_and_propagated_for_all_service_operator_actions(console_env):
    client, _ = console_env
    cid = "corr-ops-trace-42"
    hdrs = {**_auth("mock-service-operator"), "X-Correlation-ID": cid}

    r1 = client.post("/api/v1/console/actions/dictionary/sync/retry/job-77?env=development", headers=hdrs)
    assert r1.status_code == 200
    assert r1.headers["X-Correlation-ID"] == cid

    r2 = client.post("/api/v1/console/actions/dictionary/groups-cache/flush?env=development", headers=hdrs)
    assert r2.status_code == 200
    assert r2.headers["X-Correlation-ID"] == cid

    r3 = client.post("/api/v1/console/actions/table-api/exports/exp-001/cancel?env=development", headers=hdrs)
    assert r3.status_code == 200
    assert r3.json()["downstream_result"]["status"] == "cancelled"


def test_branding_preview_publish_restore_reset_and_active_fallback(console_env):
    client, sim = console_env

    # Active brand returns Portal's live tokens
    active = client.get("/api/v1/console/brand/active?env=development")
    assert active.status_code == 200
    assert active.json()["source"] == "portal"

    # Preview & Publish v2
    payload = {
        "company_name": "Northstar Analytics",
        "logo_url": "/logo-mark.svg",
        "logo_alt_en": "Northstar",
        "logo_alt_fr": "Northstar",
        "default_theme_mode": "dark",
        "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
        "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    }
    prev = client.post(
        "/api/v1/console/brand/preview?env=development",
        json=payload,
        headers=_auth("mock-brand-admin"),
    )
    assert prev.status_code == 200
    assert prev.json()["downstream_result"]["valid"] is True

    pub = client.post(
        "/api/v1/console/brand/publish?env=development",
        json=payload,
        headers=_auth("mock-brand-admin"),
    )
    assert pub.status_code == 200
    assert pub.json()["downstream_result"]["version"] == 2

    profiles = client.get("/api/v1/console/brand/profiles?env=development", headers=_auth("mock-brand-admin"))
    assert profiles.status_code == 200
    assert len(profiles.json()) == 2

    # Restore v1 -> creates v3
    restored = client.post(
        "/api/v1/console/brand/restore/1?env=development",
        headers=_auth("mock-brand-admin"),
    )
    assert restored.status_code == 200
    assert restored.json()["downstream_result"]["company_name"] == "Data Platform"

    # Reset -> creates v4
    reset = client.post(
        "/api/v1/console/brand/reset?env=development",
        headers=_auth("mock-brand-admin"),
    )
    assert reset.status_code == 200

    # Fallback when Portal is down
    sim.portal_fail = True
    fallback = client.get("/api/v1/console/brand/active?env=development")
    assert fallback.status_code == 200
    assert fallback.json()["source"] == "fallback"


def test_access_approver_governance_proxies(console_env):
    client, _ = console_env
    hdrs = _auth("mock-access-approver")

    reqs = client.get("/api/v1/console/access-requests?env=development", headers=hdrs)
    assert reqs.status_code == 200 and len(reqs.json()) == 1

    dec = client.put(
        "/api/v1/console/access-requests/req-1?env=development",
        json={"status": "approved"},
        headers=hdrs,
    )
    assert dec.status_code == 200
    assert dec.json()["downstream_result"]["status"] == "approved"

    ds = client.post(
        "/api/v1/console/table-api/datasets?env=development",
        json={"catalog": "main", "schema": "hr", "table": "headcount", "classification": "restricted"},
        headers=hdrs,
    )
    assert ds.status_code == 200
    assert len(client.get("/api/v1/console/table-api/datasets?env=development", headers=hdrs).json()) == 2

    wl = client.post(
        "/api/v1/console/table-api/workloads?env=development",
        json={"entra_app_id": "app-bi", "uc_principal": "sp_bi", "allowed_datasets": ["main.hr.headcount"]},
        headers=hdrs,
    )
    assert wl.status_code == 200
    wl_id = wl.json()["downstream_result"]["workload_id"]

    wl_del = client.delete(
        f"/api/v1/console/table-api/workloads/{wl_id}?env=development",
        headers=hdrs,
    )
    assert wl_del.status_code == 200

    quotas = client.put(
        "/api/v1/console/table-api/quotas?env=development",
        json={"warehouse_max_concurrency": 32},
        headers=hdrs,
    )
    assert quotas.status_code == 200
    assert quotas.json()["downstream_result"]["warehouse_max_concurrency"] == 32

    ob = client.get("/api/v1/console/table-api/onboarding?env=development", headers=hdrs)
    assert ob.status_code == 200
    assert ob.json()["delegated_scope"] == "TableData.Read"

    # Partial dataset patch proxy (e.g., 1-click approve/revoke)
    ds_patch = client.put(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards?env=development",
        json={"approval_status": "revoked"},
        headers=hdrs,
    )
    assert ds_patch.status_code == 200
    assert ds_patch.json()["downstream_result"]["approval_status"] == "revoked"

    # Scoped quotas GET proxy forwards scope param
    q_scoped = client.get(
        "/api/v1/console/table-api/quotas?env=development&scope=wl-1",
        headers=hdrs,
    )
    assert q_scoped.status_code == 200
    assert q_scoped.json()["scope"] == "wl-1"

    # Dictionary catalog & permissions proxies
    cat = client.get("/api/v1/console/dictionary/tables?env=development&search=grant", headers=hdrs)
    assert cat.status_code == 200
    assert cat.json()[0]["full_name"] == "main.finance.grant_awards"

    perms = client.get(
        "/api/v1/console/dictionary/tables/main/finance/grant_awards/permissions?env=development",
        headers=hdrs,
    )
    assert perms.status_code == 200
    assert perms.json()["select_principals"] == ["finance_analysts", "research_analysts"]
    assert perms.json()["browse_only_count"] == 1


def test_governance_ui_renders_table_api_field_names_and_live_onboarding(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from tests.conftest import BASE_DIR

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("SNAPSHOT_DB_PATH", str(tmp_path / "gov_ui_ro.duckdb"))
    monkeypatch.setenv("ENVIRONMENTS_CONFIG", str(BASE_DIR / "environments.example.yaml"))

    def _run_data_apis(subtab: str):
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script

        import streamlit as st
        from src.ui.data_apis import render_data_apis_hub

        class _Resp:
            def __init__(self, status_code: int, payload: Any) -> None:
                self.status_code = status_code
                self._payload = payload

            def json(self) -> Any:
                return self._payload

        class _FakeClient:
            def request(self, method: str, path: str, **_kwargs):
                if path.endswith("/onboarding"):
                    return _Resp(
                        200,
                        {
                            "service": "table-data-api",
                            "swagger_ui_url": "http://localhost:8090/docs",
                            "entra_auth": {
                                "delegated_scope": "api://table-data/TableData.Read",
                                "workload_app_role": "TableData.Workload.Read",
                            },
                        },
                    )
                if path.endswith("/table-api/datasets"):
                    return _Resp(
                        200,
                        [
                            {
                                "dataset_id": "prod_catalog.finance.gl_transactions",
                                "catalog_name": "prod_catalog",
                                "schema_name": "finance",
                                "table_name": "gl_transactions",
                                "classification": "restricted",
                                "approval_status": "approved",
                            }
                        ],
                    )
                if path.endswith("/quotas"):
                    return _Resp(200, {})
                return _Resp(200, [])

        st.session_state["data_apis_subtab"] = subtab
        render_data_apis_hub(
            _FakeClient(),  # type: ignore[arg-type]
            env_name="development",
            env_label="Development",
            can_approve_access=True,
            can_operate=True,
            primary_role="access_approver",
            locale="en",
        )

    at_pub = AppTest.from_function(_run_data_apis, kwargs={"subtab": "published"}).run()
    assert not at_pub.exception
    rendered_html = " ".join(getattr(el, "body", "") or getattr(el, "value", "") for el in at_pub.get("html"))
    assert "prod_catalog.finance.gl_transactions" in rendered_html
    assert "None.None.None" not in rendered_html
    assert "prod_catalog.finance.gl_transactions" in list(at_pub.selectbox[1].options)

    at_gw = AppTest.from_function(_run_data_apis, kwargs={"subtab": "gateway"}).run()
    assert not at_gw.exception
    captions = [el.value for el in at_gw.caption]
    assert any("api://table-data/TableData.Read" in c for c in captions)
    assert len(at_gw.get("link_button")) == 1
