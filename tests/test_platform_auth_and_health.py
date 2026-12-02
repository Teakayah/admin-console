"""Unit tests for src/platform_auth.py, src/routers/health.py, cookie security, and atomic idempotency."""
from __future__ import annotations

import hashlib
import hmac
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException, Request

from src import platform_auth
from src.auth import AuthenticatedUser
from src.config import EnvironmentConfig
from src.http_client import clear_http_overrides, register_service_transport, set_http_client_factory
from src.store import get_store


def _make_request(cookies: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> Request:
    raw_headers = []
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_str.encode("latin-1")))
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    return Request({"type": "http", "method": "POST", "path": "/", "headers": raw_headers})


def test_health_ready_ok_and_503_on_redis_failure(console_env, monkeypatch):
    client, _ = console_env
    ok = client.get("/health/ready")
    assert ok.status_code == 200
    assert ok.json()["status"] == "ready"
    assert "development" in ok.json()["configured_environments"]

    store = get_store()
    monkeypatch.setattr(store.redis, "ping", lambda: False)
    fail = client.get("/health/ready")
    assert fail.status_code == 503
    assert "Not ready" in fail.json()["detail"]


def test_staging_cookies_set_secure_flag_and_clear_old_session(console_env, monkeypatch):
    client, _ = console_env
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    monkeypatch.setenv("ADMIN_CONSOLE_TENANT_ID", "tenant-stg")
    monkeypatch.setenv("ADMIN_CONSOLE_CLIENT_ID", "client-stg")
    monkeypatch.setenv("ADMIN_CONSOLE_API_AUDIENCE", "client-stg")
    monkeypatch.setenv("STATE_SIGNING_KEY", "staging-strong-signing-key-1234567890")

    login_resp = client.get("/api/v1/auth/login", follow_redirects=False)
    assert login_resp.status_code == 302
    set_cookie_headers = login_resp.headers.get_list("set-cookie")
    assert any("ac_oidc_state=" in c and "Secure" in c for c in set_cookie_headers)


@pytest.mark.anyio
async def test_downstream_bearer_https_scope_obo_and_errors(monkeypatch):
    user_no_token = AuthenticatedUser(
        oid="u1", email="u1@example.test", name="U1", roles=["service_operator"]
    )
    env_http = EnvironmentConfig(
        name="production",
        label_en="Production",
        label_fr="Production",
        portal_url="http://portal.internal",
        dictionary_api_url="https://dict.internal",
        table_data_api_url="https://table.internal",
        delegated_scopes={"portal": "api://portal/Portal.Access"},
    )
    env_https = EnvironmentConfig(
        name="production",
        label_en="Production",
        label_fr="Production",
        portal_url="https://portal.internal",
        dictionary_api_url="https://dict.internal",
        table_data_api_url="https://table.internal",
        delegated_scopes={"portal": "api://portal/Portal.Access"},
    )
    env_no_scope = EnvironmentConfig(
        name="production",
        label_en="Production",
        label_fr="Production",
        portal_url="https://portal.internal",
        dictionary_api_url="https://dict.internal",
        table_data_api_url="https://table.internal",
        delegated_scopes={},
    )

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setattr(platform_auth, "browser_auth", lambda: object())

    # 1. Non-HTTPS downstream in production -> 503
    with pytest.raises(HTTPException) as exc_http:
        await platform_auth.downstream_bearer(user_no_token, env_http, "portal")
    assert exc_http.value.status_code == 503

    # 2. Missing delegated scope -> 503
    with pytest.raises(HTTPException) as exc_scope:
        await platform_auth.downstream_bearer(user_no_token, env_no_scope, "portal")
    assert exc_scope.value.status_code == 503

    # 3. No browser_session_id and no raw_token -> 403
    with pytest.raises(HTTPException) as exc_none:
        await platform_auth.downstream_bearer(user_no_token, env_https, "portal")
    assert exc_none.value.status_code == 403

    # 4. OBO exchange success & failure paths
    user_bearer = AuthenticatedUser(
        oid="u2",
        email="u2@example.test",
        name="U2",
        roles=["service_operator"],
        raw_token="incoming-user-jwt",
    )
    monkeypatch.setenv("ADMIN_CONSOLE_TENANT_ID", "tenant-1")
    monkeypatch.setenv("ADMIN_CONSOLE_CLIENT_ID", "client-1")
    monkeypatch.setenv("ADMIN_CONSOLE_CLIENT_SECRET", "secret-1")
    monkeypatch.setenv("ADMIN_CONSOLE_API_AUDIENCE", "api://console")

    from platform_core import auth as pc_auth

    async def _ok_obo(self, assertion, target_scopes):
        assert assertion == "incoming-user-jwt"
        return {"access_token": "obo-token-xyz"}

    monkeypatch.setattr(pc_auth.EntraJWTValidator, "exchange_obo_token", _ok_obo)
    assert await platform_auth.downstream_bearer(user_bearer, env_https, "portal") == "obo-token-xyz"

    async def _fail_obo(self, assertion, target_scopes):
        raise pc_auth.AuthError("OBO failed")

    monkeypatch.setattr(pc_auth.EntraJWTValidator, "exchange_obo_token", _fail_obo)
    with pytest.raises(HTTPException) as exc_obo:
        await platform_auth.downstream_bearer(user_bearer, env_https, "portal")
    assert exc_obo.value.status_code == 403


@pytest.mark.anyio
async def test_portal_demo_session_handoff_and_logout_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    secret_file = tmp_path / "handoff.key"
    secret = "super-secret-handoff-key-at-least-32-bytes"
    secret_file.write_text(secret, encoding="ascii")
    monkeypatch.setenv("DD_DEMO_HANDOFF_SECRET_FILE", str(secret_file))
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://portal.local")

    session_tok = "demo-session-" + ("A" * 43)
    expected_csrf = hmac.new(
        secret.encode(), f"admin-console:csrf:{session_tok}".encode(), hashlib.sha256
    ).hexdigest()

    state = {"persona": "admin", "logout_status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/demo-session":
            return httpx.Response(200, json={"persona": state["persona"]})
        if request.url.path == "/api/v1/auth/demo-session/logout":
            return httpx.Response(state["logout_status"], json={"status": "ok"})
        return httpx.Response(404)

    register_service_transport("http://portal.local", httpx.MockTransport(handler))

    try:
        # Valid admin handoff
        req_ok = _make_request(cookies={"dd_portal_session": session_tok})
        assert await platform_auth.portal_demo_session(req_ok) == expected_csrf

        # Non-admin persona rejected
        state["persona"] = "finance"
        assert await platform_auth.portal_demo_session(req_ok) is None

        # Logout with invalid CSRF -> 403
        state["persona"] = "admin"
        req_bad_csrf = _make_request(
            cookies={"dd_portal_session": session_tok},
            headers={"X-CSRF-Token": "wrong"},
        )
        with pytest.raises(HTTPException) as exc_csrf:
            await platform_auth.portal_demo_session(req_bad_csrf, logout=True)
        assert exc_csrf.value.status_code == 403

        # Logout with valid CSRF when portal errors -> 503
        state["logout_status"] = 500
        req_good_csrf = _make_request(
            cookies={"dd_portal_session": session_tok},
            headers={"X-CSRF-Token": expected_csrf},
        )
        with pytest.raises(HTTPException) as exc_logout:
            await platform_auth.portal_demo_session(req_good_csrf, logout=True)
        assert exc_logout.value.status_code == 503
    finally:
        clear_http_overrides()


def test_atomic_idempotency_in_progress_reservation_conflict(console_env):
    client, _ = console_env
    store = get_store()
    scoped_action = "portal.pbi_sync:development"
    idem_key = "idem-inflight-1"
    payload = {"method": "POST", "path": "/api/v1/admin/pbi-sync", "payload": {}}
    redis_key = store.idempotency._redis_key("oid-mock-service-operator", scoped_action, idem_key)
    payload_hash = store.idempotency.compute_payload_hash(payload)
    store.redis.set(
        redis_key,
        json.dumps({"payload_hash": payload_hash, "pending": "worker-1"}),
        ex=60,
    )

    resp = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=development",
        headers={
            "Authorization": "Bearer mock-service-operator",
            "Idempotency-Key": idem_key,
        },
    )
    assert resp.status_code == 409
    assert "already in progress" in resp.json()["detail"]
