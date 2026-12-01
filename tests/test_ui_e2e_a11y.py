"""Playwright UI E2E and WCAG 2.1 AA axe-core accessibility tests (routed via in-process TestClient)."""
from __future__ import annotations

import httpx
import pytest
from axe_playwright_python.sync_playwright import Axe
from fastapi.testclient import TestClient
from playwright.sync_api import Route, expect, sync_playwright

from src.config import BASE_DIR
from src.http_client import clear_http_overrides, register_service_transport
from src.main import app
from src.store import reset_store
from tests.conftest import DownstreamSimState, build_downstream_apps

AXE_TAGS = {"runOnly": {"type": "tag", "values": ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]}}
BASE_ORIGIN = "http://admin-console.local"


def _attach_testclient_router(page, client: TestClient) -> None:
    """Fulfill Playwright browser requests in-process through FastAPI TestClient."""

    def handle_route(route: Route) -> None:
        req = route.request
        url = req.url
        if not url.startswith(BASE_ORIGIN):
            route.abort()
            return
        path = url[len(BASE_ORIGIN) :] or "/"
        fwd_headers = {
            k: v
            for k, v in req.headers.items()
            if k.lower() not in ("host", "content-length", "connection")
        }
        resp = client.request(
            method=req.method,
            url=path,
            headers=fwd_headers,
            content=req.post_data_buffer if req.post_data_buffer else None,
        )
        headers_out = {}
        for k, v in resp.headers.items():
            if k.lower() not in ("content-encoding", "transfer-encoding", "content-length"):
                headers_out[k] = v
        route.fulfill(
            status=resp.status_code,
            headers=headers_out,
            body=resp.content,
        )

    page.route(f"{BASE_ORIGIN}/**", handle_route)


@pytest.mark.e2e
def test_ui_bilingual_theme_wcag_and_operations_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("STATE_DB_PATH", str(tmp_path / "e2e.sqlite"))
    monkeypatch.setenv("ENVIRONMENTS_CONFIG", str(BASE_DIR / "environments.example.yaml"))
    reset_store()
    clear_http_overrides()

    sim = DownstreamSimState(environment="development")
    portal_app, dict_app, table_app = build_downstream_apps(sim)
    register_service_transport("http://localhost:8000", httpx.ASGITransport(app=portal_app))
    register_service_transport("http://localhost:8080", httpx.ASGITransport(app=dict_app))
    register_service_transport("http://localhost:8090", httpx.ASGITransport(app=table_app))

    axe = Axe()
    page_errors: list[str] = []

    try:
        with TestClient(app) as client, sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            _attach_testclient_router(page, client)

            page.goto(f"{BASE_ORIGIN}/", wait_until="networkidle")
            expect(page.locator("#signin-headline")).to_contain_text(
                "Operate, brand, and govern your data platform."
            )

            # Axe WCAG 2.1 AA check on sign-in (Light)
            signin_light = axe.run(page, options=AXE_TAGS)
            assert signin_light.response["violations"] == [], signin_light.response["violations"]

            # Switch EN -> FR -> EN and verify visible UI updates
            page.get_by_role("button", name="FR", exact=True).click()
            expect(page.locator("#signin-headline")).to_contain_text(
                "Exploitez, personnalisez et gouvernez votre plateforme de données."
            )
            page.get_by_role("button", name="EN", exact=True).click()
            expect(page.locator("#signin-headline")).to_contain_text(
                "Operate, brand, and govern your data platform."
            )

            # Switch theme to Dark and re-check Axe WCAG 2.1 AA
            page.locator("#theme-select").select_option("dark")
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            signin_dark = axe.run(page, options=AXE_TAGS)
            assert signin_dark.response["violations"] == [], signin_dark.response["violations"]

            # Sign in as Platform Admin mock persona
            page.get_by_test_id("mock-login-mock-admin").click()
            expect(page.get_by_test_id("role-badge")).to_contain_text("Platform Admin")
            expect(page.get_by_test_id("service-panel-portal")).to_be_visible()
            expect(page.get_by_test_id("service-panel-dictionary_api")).to_be_visible()
            expect(page.get_by_test_id("service-panel-table_data_api")).to_be_visible()

            # Axe WCAG 2.1 AA on Overview (Dark)
            ov_dark = axe.run(page, options=AXE_TAGS)
            assert ov_dark.response["violations"] == [], ov_dark.response["violations"]

            # Switch to Light mode, visit Operations, trigger Power BI sync via Confirmation Modal
            page.locator("#theme-select").select_option("light")
            page.locator("#tab-operations").click()
            page.get_by_test_id("btn-pbi-sync").click()
            expect(page.locator("#confirm-modal-title")).to_be_visible()
            page.get_by_test_id("confirm-dispatch-btn").click()
            expect(page.locator(".notice-success")).to_contain_text("Correlation ID:")

            # Visit Branding Studio, Governance, and Unified Audit Trail
            page.locator("#tab-branding").click()
            expect(page.locator("#branding-heading")).to_be_visible()

            page.locator("#tab-governance").click()
            expect(page.locator("#gov-heading")).to_be_visible()

            page.locator("#tab-audit").click()
            expect(page.locator("#audit-heading")).to_be_visible()
            expect(page.locator(".data-table tbody tr").first).to_be_visible()

            # Axe WCAG 2.1 AA on Audit Trail (Light)
            audit_light = axe.run(page, options=AXE_TAGS)
            assert audit_light.response["violations"] == [], audit_light.response["violations"]

            assert page_errors == []
            browser.close()
    finally:
        clear_http_overrides()
        reset_store()
