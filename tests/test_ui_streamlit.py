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
        details = [el.proto.body for el in at.get("html") if 'class="admin-service-details"' in el.proto.body]
        assert len([html for html in details if "<dt>Readiness</dt><dd>Ready · HTTP 200</dd>" in html]) == 3
        assert any("<dt>Storage</dt><dd>Reachable</dd>" in html for html in details)
        assert all(el.proto.label != "Open diagnostics" for el in at.get("link_button"))

        # Switch theme to Dark and locale to FR
        _click_button(at, "platform_theme_dark")
        at.run()
        assert not at.exception

        _click_button(at, "platform_lang_fr")
        at.run()
        assert not at.exception
        assert "Vue d'ensemble" in [b.label for b in at.button]
        assert any("<dt>Disponibilité</dt><dd>Prêt · HTTP 200</dd>" in el.proto.body for el in at.get("html"))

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


def test_api_monitor_shows_activity_and_flags_outdated_counts(tmp_path, monkeypatch):
    sim = _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15).run()
        _click_button(at, "platform_persona_mock-ops-viewer")
        at.run()
        _click_button(at, "platform_nav_api_monitor")
        at.run()
        assert not at.exception
        html = "\n".join(el.proto.body for el in at.get("html"))
        assert '<h1 class="platform-section-title">Table Data API monitor</h1>' in html
        assert at.toggle(key="api_monitor_auto_refresh").value is False
        assert len(at.session_state["api_monitor_checks"]["development"]) == 1
        assert 'class="platform-kpi-strip"' in html
        assert "<dt>Readiness</dt><dd>Ready · HTTP 200</dd>" in html
        assert all(el.proto.label != "Open diagnostics" for el in at.get("link_button"))
        assert '<div class="platform-eyebrow">Queued exports</div><div class="platform-kpi-value">2</div>' in html
        assert "Oldest waiting · 92 s" in html
        assert '<div class="platform-eyebrow">Failed exports in the last hour</div><div class="platform-kpi-value">4</div>' in html
        assert 'class="platform-editorial-table"' in html
        assert "/api/v1/exports" in html
        assert "support-42" in html
        assert "export queue has stopped moving" in html
        assert any("320 s observed" in element.value for element in at.caption)
        assert "Active since" in html
        assert "6 of 11 requests" in html
        assert at.get("vega_lite_chart")

        at.text_input(key="api_monitor_error_search").set_value("different-id").run()
        html = "\n".join(el.proto.body for el in at.get("html"))
        assert "No recent request error matches this ID" in html
        assert "support-42" not in html

        _click_button(at, "platform_lang_fr")
        at.run()
        html = "\n".join(el.proto.body for el in at.get("html"))
        assert '<h2 class="platform-section-title">Requêtes clientes</h2>' in html
        assert "Exports et synchronisation" in html
        _click_button(at, "platform_lang_en")
        at.run()

        sim.table_api_fail = True
        _click_button(at, "api_monitor_refresh")
        at.run()
        assert not at.exception
        assert at.session_state["api_monitor_checks"]["development"][0][1] == "unavailable"
        html = "\n".join(el.proto.body for el in at.get("html"))
        assert 'class="platform-kpi-strip"' not in html
        assert "Current activity is unavailable" in html
        assert "<dt>Readiness</dt><dd>Not ready · HTTP 503</dd>" in html
    finally:
        clear_http_overrides()
        reset_store()


def test_api_monitor_trend_filters_and_alert_actions(tmp_path, monkeypatch):
    sim = _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15).run()
        _click_button(at, "platform_persona_mock-ops-viewer")
        at.run()
        _click_button(at, "platform_nav_api_monitor")
        at.run()
        assert sim.call_counts["table_api_trend_15"] == 1
        at.selectbox(key="api_monitor_trend_minutes").select(60).run()
        assert sim.call_counts["table_api_trend_60"] == 1
        at.selectbox(key="api_monitor_trend_route").select("POST /api/v1/exports").run()
        at.selectbox(key="api_monitor_trend_metric").select("error_rate").run()
        assert not at.exception
        assert "5xx rate (%)" in "\n".join(el.proto.body for el in at.get("html"))
        chart, = at.get("vega_lite_chart")
        assert chart.proto.datasets[0].name == "api_trend"

        _click_button(at, "platform_lang_fr")
        at.run()
        assert at.selectbox(key="api_monitor_trend_minutes").value == 60
        at.selectbox(key="api_monitor_trend_metric").select("p95_ms").run()
        assert any("borne supérieure" in element.value for element in at.caption)

        _click_button(at, "api_monitor_alert_errors")
        at.run()
        html = "\n".join(el.proto.body for el in at.get("html"))
        assert "support-503" in html and "support-42" not in html

        _click_button(at, "api_monitor_export_queue_stalled_exports")
        at.run()
        assert not at.exception
        assert at.session_state["ac_tab"] == "operations"
    finally:
        clear_http_overrides()
        reset_store()


def test_api_monitor_follow_and_notification_link(tmp_path, monkeypatch):
    _setup_streamlit_env(tmp_path, monkeypatch)
    try:
        at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15).run()
        at.query_params.update({"notification_view": "api_monitor", "env": "development"})
        _click_button(at, "platform_persona_mock-ops-viewer")
        at.run()
        assert at.session_state["ac_tab"] == "api_monitor"
        assert "notification_view" not in at.query_params
        assert _get_button(at, "api_monitor_follow").label == "Follow this page"
        _click_button(at, "api_monitor_follow")
        at.run()
        assert not at.exception
        assert _get_button(at, "api_monitor_follow").label == "Unfollow this page"
        html = "\n".join(el.proto.body for el in at.get("html"))
        assert "Enable Chrome notifications" in html and "data-notifications" in html
        _click_button(at, "api_monitor_follow")
        at.run()
        assert _get_button(at, "api_monitor_follow").label == "Follow this page"
        assert all("data-notifications" not in el.proto.body for el in at.get("html"))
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


def test_admin_console_widgets_pass_wcag_css_audit():
    from platform_ui.theme import DEFAULT_BRAND_PROFILE, audit_theme_css_wcag, build_theme_css, discover_streamlit_widgets

    discovered = discover_streamlit_widgets([BASE_DIR / "app.py", BASE_DIR / "src" / "ui"])
    assert {
        "button", "link_button", "selectbox", "number_input", "dataframe", "toggle", "checkbox",
        "file_uploader", "color_picker",
    } <= discovered
    for mode in ("light", "dark", "system"):
        violations = audit_theme_css_wcag(
            build_theme_css(DEFAULT_BRAND_PROFILE, theme_mode=mode, airgapped=True),
            required_widgets=discovered,
        )
        assert violations == [], f"Admin Console WCAG CSS audit failed in {mode}: {violations}"
