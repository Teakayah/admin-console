"""Streamlit AppTest suite covering sign-in, EN/FR, Light/Dark, all 5 panels, confirmation, and RBAC."""
from __future__ import annotations

import httpx
from streamlit.testing.v1 import AppTest

from platform_core.sync_worker import DEFAULT_DLQ_STREAM
from src.config import BASE_DIR
from src.http_client import clear_http_overrides, register_service_transport
from src.store import InMemoryRedisClient, get_store, reset_store
from tests.conftest import DownstreamSimState, build_downstream_apps


def _setup_streamlit_env(tmp_path, monkeypatch):
    snap = tmp_path / "admin_console_ro.duckdb"
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("AIRGAPPED_MODE", "true")
    monkeypatch.setenv("SNAPSHOT_DB_PATH", str(snap))
    monkeypatch.setenv("ENVIRONMENTS_CONFIG", str(BASE_DIR / "environments.example.yaml"))
    monkeypatch.delenv("ADMIN_CONSOLE_API_URL", raising=False)

    reset_store(redis_client=InMemoryRedisClient(), snapshot_path=snap)
    clear_http_overrides()

    sim = DownstreamSimState(environment="development")
    portal_app, dict_app, table_app = build_downstream_apps(sim)
    register_service_transport("http://localhost:8000", httpx.ASGITransport(app=portal_app))
    register_service_transport("http://localhost:8080", httpx.ASGITransport(app=dict_app))
    register_service_transport("http://localhost:8090", httpx.ASGITransport(app=table_app))
    return sim


def _click_button(at: AppTest, key: str) -> None:
    for btn in at.button:
        if btn.key == key:
            btn.click()
            return
    raise AssertionError(f"Button with key '{key}' not found. Available: {[b.key for b in at.button]}")


def _get_button(at: AppTest, key: str):
    for btn in at.button:
        if btn.key == key:
            return btn
    raise AssertionError(f"Button with key '{key}' not found.")


def test_streamlit_signin_overview_partial_outage_locale_and_theme(tmp_path, monkeypatch):
    sim = _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
        at.run()
        assert not at.exception

        # Sign-in view shows mock personas when enabled
        _click_button(at, "platform_persona_mock-admin")
        at.run()
        assert not at.exception
        assert "Platform health overview" in [s.value for s in at.subheader]

        # Switch theme to Dark and locale to FR
        _click_button(at, "platform_theme_dark")
        at.run()
        assert not at.exception

        _click_button(at, "platform_lang_fr")
        at.run()
        assert not at.exception
        assert "Vue d'ensemble" in [b.label for b in at.button]

        # Switch back to EN and simulate partial outage on Dictionary API
        _click_button(at, "platform_lang_en")
        at.run()
        sim.dictionary_fail = True
        _click_button(at, "overview_refresh_btn")
        at.run()
        assert not at.exception
        rendered_md = "\n".join(m.value for m in at.markdown)
        assert "Data Portal" in rendered_md
        assert "Data Dictionary API" in rendered_md
        assert "Unavailable" in rendered_md
        assert "Healthy" in rendered_md
    finally:
        clear_http_overrides()
        reset_store()


def test_streamlit_operations_confirmation_dlq_branding_governance_audit(tmp_path, monkeypatch):
    sim = _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        store = get_store()
        store.redis.xadd(
            DEFAULT_DLQ_STREAM,
            {
                "op": "upsert",
                "table": "console_audit_log",
                "pk_field": "event_id",
                "pk_value": "ac-ui-dlq-1",
                "payload_json": '{"event_id": "ac-ui-dlq-1"}',
                "updated_at": "2026-12-01T20:00:00Z",
                "actor": "ops@research-org.ca",
                "correlation_id": "corr-ui-dlq",
                "attempts": "3",
                "error": "Simulated warehouse error",
                "failed_at": "2026-12-01T20:01:00Z",
            },
        )

        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
        at.run()
        _click_button(at, "platform_persona_mock-admin")
        at.run()

        # 1. Operations panel -> Trigger Power BI Sync -> Confirm modal -> Dispatched
        _click_button(at, "platform_nav_operations")
        at.run()
        assert "Service operations" in [s.value for s in at.subheader]
        _click_button(at, "ops_pbi_sync_btn")
        at.run()
        _click_button(at, "ops_confirm_ok")
        at.run()
        assert sim.call_counts.get("pbi_sync") == 1
        assert any("Action completed" in s.value for s in at.success)

        # Retry DLQ entry via Operations panel
        dlq_retry_keys = [b.key for b in at.button if b.key and b.key.startswith("ops_retry_dlq_")]
        assert len(dlq_retry_keys) == 1
        _click_button(at, dlq_retry_keys[0])
        at.run()
        _click_button(at, "ops_confirm_ok")
        at.run()
        assert store.redis.xlen(DEFAULT_DLQ_STREAM) == 0

        # 2. Branding Studio panel
        _click_button(at, "platform_nav_branding")
        at.run()
        assert "Company Branding Studio" in [s.value for s in at.subheader]
        _click_button(at, "brand_preview_btn")
        at.run()
        assert any("WCAG 2.1 AA contrast checks passed" in s.value for s in at.success)

        # 3. Access & API Governance panel -> Approve request
        _click_button(at, "platform_nav_governance")
        at.run()
        assert "Access & API Governance" in [s.value for s in at.subheader]
        _click_button(at, "gov_approve_req-1")
        at.run()
        _click_button(at, "gov_confirm_ok")
        at.run()
        assert sim.access_requests[0]["status"] == "approved"

        # 4. Unified Audit Trail panel
        _click_button(at, "platform_nav_audit")
        at.run()
        assert "Unified Audit Trail" in [s.value for s in at.subheader]
        assert len(at.dataframe) == 1
    finally:
        clear_http_overrides()
        reset_store()


def test_streamlit_operations_viewer_role_gating(tmp_path, monkeypatch):
    _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
        at.run()
        _click_button(at, "platform_persona_mock-ops-viewer")
        at.run()

        _click_button(at, "platform_nav_operations")
        at.run()
        assert _get_button(at, "ops_pbi_sync_btn").disabled is True
        assert any("read-only access" in i.value for i in at.info)

        _click_button(at, "platform_nav_branding")
        at.run()
        assert any("cannot modify brand profiles" in i.value for i in at.info)

        _click_button(at, "platform_nav_governance")
        at.run()
        assert any("cannot approve access" in i.value for i in at.info)
    finally:
        clear_http_overrides()
        reset_store()
