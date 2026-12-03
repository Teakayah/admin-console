"""Streamlit AppTest suite covering sign-in, EN/FR, Light/Dark, all 5 panels, confirmation, and RBAC."""
from __future__ import annotations

import httpx
from streamlit.testing.v1 import AppTest

from src.config import BASE_DIR
from src.http_client import clear_http_overrides, register_service_transport
from src.store import InMemoryRedisClient, get_store, reset_store
from tests.conftest import DownstreamSimState, build_downstream_apps, seed_dead_letter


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
        assert "Platform health overview" in [s.value for s in at.title]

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
        rendered_html = "\n".join(element.proto.body for element in at.get("html"))
        assert "Data Portal" in rendered_html
        assert "Data Dictionary API" in rendered_html
        assert "Unavailable" in rendered_html
        assert "Healthy" in rendered_html
    finally:
        clear_http_overrides()
        reset_store()


def test_streamlit_operations_confirmation_dlq_branding_governance_audit(tmp_path, monkeypatch):
    sim = _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        store = get_store()
        seed_dead_letter(store, "ac-ui-dlq-1")

        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
        at.run()
        _click_button(at, "platform_persona_mock-admin")
        at.run()

        # 1. Operations panel -> Trigger Power BI Sync -> Confirm modal -> Dispatched
        _click_button(at, "platform_nav_operations")
        at.run()
        assert "Service operations" in [s.value for s in at.title]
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
        assert store.redis.xlen(store.dlq_stream) == 0

        # 2. Branding Studio panel
        _click_button(at, "platform_nav_branding")
        at.run()
        assert "Company Branding Studio" in [s.value for s in at.title]
        samples = [node.proto.body for node in at.get("html") if 'class="admin-brand-sample"' in node.proto.body]
        assert len(samples) == 2
        assert all("platform-default-logo" in sample for sample in samples)
        _click_button(at, "brand_preview_btn")
        at.run()
        assert any("WCAG 2.1 AA contrast checks passed" in s.value for s in at.success)

        # 3. Access & API Governance panel -> Approve request
        _click_button(at, "platform_nav_governance")
        at.run()
        assert "Access & API Governance" in [s.value for s in at.title]
        _click_button(at, "gov_approve_req-1")
        at.run()
        _click_button(at, "gov_confirm_ok")
        at.run()
        assert sim.access_requests[0]["status"] == "approved"

        # 4. Unified Audit Trail panel
        _click_button(at, "platform_nav_audit")
        at.run()
        assert "Unified Audit Trail" in [s.value for s in at.title]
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


def test_streamlit_sanitized_errors_and_dynamic_default_environment(tmp_path, monkeypatch):
    _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        import app as streamlit_app
        from src.ui.client import ConsoleBackendClient

        # 1. Dynamic default environment honors ENVIRONMENT / registry
        monkeypatch.setenv("ENVIRONMENT", "staging")
        assert streamlit_app._default_environment_name() == "staging"

        # Falls back to first registry environment when ENVIRONMENT is not in registry
        monkeypatch.setenv("ENVIRONMENT", "sandbox")
        assert streamlit_app._default_environment_name() == "development"

        monkeypatch.setenv("ENVIRONMENT", "development")

        # 2. Overview load failure never leaks raw exception text
        class _BrokenClient:
            def get_overview(self, env: str):
                raise RuntimeError("SECRET_INTERNAL_TRACE_123")

        at_err = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
        at_err.run()

        def _boom(_self, persona: str):
            raise RuntimeError("SENSITIVE_AUTH_DETAIL_XYZ")

        monkeypatch.setattr(ConsoleBackendClient, "mock_login", _boom)
        _click_button(at_err, "platform_persona_mock-admin")
        at_err.run()
        errors_text = "\n".join(e.value for e in at_err.error)
        assert "Authentication failed" in errors_text
        assert "SENSITIVE_AUTH_DETAIL_XYZ" not in errors_text

        # Restore mock_login, verify overview & branding sanitized errors
        monkeypatch.undo()
        _setup_streamlit_env(tmp_path, monkeypatch)
        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
        at.run()
        _click_button(at, "platform_persona_mock-admin")
        at.run()

        # Invalid hex in Branding Studio shows localized contrast warning without raw ValueError
        _click_button(at, "platform_nav_branding")
        at.run()
        for ti in at.text_input:
            if ti.key == "brand_light_paper":
                ti.set_value("not-a-hex")
                break
        at.run()
        brand_errors = "\n".join(e.value for e in at.error)
        assert "Contrast validation warning" in brand_errors
        assert "ValueError" not in brand_errors

        # Overview unit call with failing backend logs warning and shows localized message only
        monkeypatch.setattr(ConsoleBackendClient, "get_overview", _BrokenClient().get_overview)
        at_ov = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
        at_ov.run()
        _click_button(at_ov, "platform_persona_mock-admin")
        at_ov.run()
        ov_errors = "\n".join(e.value for e in at_ov.error)
        assert "Could not load environment overview" in ov_errors
        assert "SECRET_INTERNAL_TRACE_123" not in ov_errors
    finally:
        clear_http_overrides()
        reset_store()
