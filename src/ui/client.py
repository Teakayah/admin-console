"""Backend client, bilingual LocaleCatalog, BrandProfileClient, and session helpers for Streamlit UI."""
from __future__ import annotations

import os
import uuid
from collections.abc import Mapping
from functools import lru_cache
from typing import Any, Optional

import httpx
from platform_core.http_client import service_tls_context
from platform_core.outbox import run_with_snapshot_reload
from platform_core.preferences import SharedThemePreferences, ThemePreferences, ThemePreferenceStore
from platform_ui.i18n import LocaleCatalog
from platform_ui.theme import BrandProfileClient

from src.config import BASE_DIR, get_environment, get_environment_config, get_tenant_id, is_mock_auth_enabled
from src.store import StateStore, get_store


@lru_cache(maxsize=1)
def get_locale_catalog() -> LocaleCatalog:
    """Return cached ``platform_ui.LocaleCatalog`` loaded from ``locale/{en,fr}.json``."""
    return LocaleCatalog(BASE_DIR / "locale")


def translate(key: str, *, locale: str = "en", **kwargs: Any) -> str:
    """Translate ``key`` from the Admin Console bilingual catalog."""
    return get_locale_catalog().t(key, locale=locale, **kwargs)


def build_brand_client(env_name: str) -> BrandProfileClient:
    """Build a ``platform_ui.BrandProfileClient`` for ``env_name`` honoring test ASGI transports."""
    cfg = get_environment_config(env_name)
    portal_url = cfg.portal_url if cfg else ""
    return BrandProfileClient(portal_base_url=portal_url, ttl_seconds=30.0, timeout_seconds=3.0)


class ConsoleThemePreferences(ThemePreferenceStore):
    def __init__(self, store: StateStore, principal_id: str) -> None:
        super().__init__(store.outbox, store.db_manager, principal_id=principal_id)
        self.store = store

    def load(self) -> str | None:
        return run_with_snapshot_reload(
            super().load,
            self.store.reload_snapshot,
            on_exhausted=lambda: None,
        )


def build_theme_preferences(principal_id: str) -> ThemePreferences | None:
    """Return a durable ``ThemePreferenceStore`` keyed by authenticated principal OID."""
    if not principal_id or not principal_id.strip():
        return None
    store = get_store()
    fallback = ConsoleThemePreferences(store, principal_id)
    tenant = get_tenant_id()
    demo = is_mock_auth_enabled()
    if not tenant and not demo:
        return fallback
    theme_id = "mock-oid-admin" if demo and principal_id == "oid-mock-admin" else principal_id
    return SharedThemePreferences(store.redis, tenant_id=tenant, principal_id=theme_id, demo=demo, fallback=fallback)


class ConsoleBackendClient:
    """HTTP client talking either to ``ADMIN_CONSOLE_API_URL`` or in-process FastAPI ``TestClient``."""

    def __init__(
        self, api_base_url: Optional[str] = None, *, browser_cookies: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        resolved = (
            api_base_url
            if api_base_url is not None
            else os.environ.get("ADMIN_CONSOLE_API_URL", "")
        ).strip()
        self.api_base_url = resolved.rstrip("/")
        allowed_cookies = {"__Host-admin-console-session", "admin-console-session", "ac_session", "ac_csrf_token"}
        if is_mock_auth_enabled():
            allowed_cookies.add("dd_portal_session")
        cookies = {key: value for key, value in (browser_cookies or {}).items() if key in allowed_cookies}
        if self.api_base_url:
            if get_environment() != "development" and not self.api_base_url.startswith("https://"):
                raise RuntimeError("ADMIN_CONSOLE_API_URL must use HTTPS outside development.")
            self._client: httpx.Client = httpx.Client(
                base_url=self.api_base_url,
                timeout=15.0,
                cookies=cookies,
                trust_env=False,
                verify=service_tls_context(),
                transport=transport,
            )
        else:
            if get_environment() != "development":
                raise RuntimeError("ADMIN_CONSOLE_API_URL is required outside development.")
            from fastapi.testclient import TestClient

            from src.main import app as fastapi_app

            self._client = TestClient(fastapi_app, cookies=cookies)
        self.csrf_token: Optional[str] = None

    def close(self) -> None:
        self._client.close()

    def _headers(
        self,
        *,
        method: str = "GET",
        target_env: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "X-Correlation-ID": correlation_id or str(uuid.uuid4()),
        }
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            csrf = self.csrf_token or self._client.cookies.get("ac_csrf_token")
            if csrf:
                headers["X-CSRF-Token"] = csrf
        if target_env:
            headers["X-Target-Environment"] = target_env
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[dict[str, Any]] = None,
        form: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        target_env: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> httpx.Response:
        headers = self._headers(
            method=method,
            target_env=target_env,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )
        return self._client.request(
            method=method.upper(),
            url=path,
            params=params,
            json=json_body,
            data=form,
            files=files,
            headers=headers,
        )

    def get_session_status(self) -> dict[str, Any]:
        resp = self.request("GET", "/api/v1/auth/session-status")
        resp.raise_for_status()
        data = resp.json()
        if data.get("user") and data["user"].get("csrf_token"):
            self.csrf_token = data["user"]["csrf_token"]
        return data

    def list_mock_personas(self) -> list[dict[str, Any]]:
        resp = self.request("GET", "/api/v1/auth/mock-personas")
        if resp.status_code != 200:
            return []
        return resp.json()

    def mock_login(self, persona: str) -> dict[str, Any]:
        resp = self.request("POST", "/api/v1/auth/mock-login", json_body={"persona": persona})
        resp.raise_for_status()
        profile = resp.json()
        self.csrf_token = profile.get("csrf_token") or self._client.cookies.get("ac_csrf_token")
        return profile

    def logout(self) -> None:
        resp = self.request("POST", "/api/v1/auth/logout")
        if resp.status_code >= 400:
            resp.raise_for_status()
        self._client.cookies.clear()
        self.csrf_token = None

    def list_environments(self) -> list[dict[str, Any]]:
        resp = self.request("GET", "/api/v1/console/environments")
        resp.raise_for_status()
        return resp.json()

    def get_overview(self, env: str) -> dict[str, Any]:
        resp = self.request("GET", "/api/v1/console/overview", params={"env": env})
        resp.raise_for_status()
        return resp.json()

    def get_table_api_status(self, env: str, *, trend_minutes: int = 15) -> dict[str, Any]:
        resp = self.request("GET", "/api/v1/console/table-api/status", params={"env": env, "trend_minutes": trend_minutes})
        resp.raise_for_status()
        return resp.json()

    def get_table_api_follow(self, env: str) -> dict[str, Any]:
        resp = self.request("GET", "/api/v1/console/table-api/follow", params={"env": env})
        resp.raise_for_status()
        return resp.json()

    def set_table_api_follow(self, env: str, following: bool) -> None:
        resp = self.request(
            "PUT", "/api/v1/console/table-api/follow", params={"env": env}, json_body={"following": following},
        )
        resp.raise_for_status()

    def get_active_brand(self, env: str) -> dict[str, Any]:
        resp = self.request("GET", "/api/v1/console/brand/active", params={"env": env})
        if resp.status_code != 200:
            return {}
        return resp.json()
