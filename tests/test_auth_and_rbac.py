"""Authentication, Entra OIDC PKCE, CSRF, session isolation, and 4-role RBAC matrix tests."""
from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from src.config import DEFAULT_DARK_TOKENS, DEFAULT_LIGHT_TOKENS, validate_startup_config
from src.http_client import set_http_client_factory


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _generate_rsa_jwk(kid: str = "key-1"):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_numbers = private_key.public_key().public_numbers()

    def _b64uint(n: int) -> str:
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    jwk = {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": kid,
        "n": _b64uint(public_numbers.n),
        "e": _b64uint(public_numbers.e),
    }
    return priv_pem, jwk


def test_fail_closed_startup_validation_in_production(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    monkeypatch.delenv("ADMIN_CONSOLE_TENANT_ID", raising=False)
    monkeypatch.delenv("ADMIN_CONSOLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ADMIN_CONSOLE_API_AUDIENCE", raising=False)
    with pytest.raises(RuntimeError, match="Missing required production Entra OIDC settings"):
        validate_startup_config()

    monkeypatch.setenv("ADMIN_CONSOLE_TENANT_ID", "tenant-1")
    monkeypatch.setenv("ADMIN_CONSOLE_CLIENT_ID", "client-1")
    monkeypatch.setenv("ADMIN_CONSOLE_API_AUDIENCE", "api://admin-console")
    monkeypatch.setenv("STATE_SIGNING_KEY", "dev-only-ephemeral-signing-key-change-in-production")
    with pytest.raises(RuntimeError, match="STATE_SIGNING_KEY"):
        validate_startup_config()

    monkeypatch.setenv("STATE_SIGNING_KEY", "super-strong-prod-key-9876543210")
    monkeypatch.setenv("ALLOWED_ORIGINS", "*")
    with pytest.raises(RuntimeError, match="Wildcard"):
        validate_startup_config()

    monkeypatch.setenv("ALLOWED_ORIGINS", "https://admin-console.internal")
    validate_startup_config()


def test_mock_auth_disabled_outside_dev(console_env, monkeypatch):
    client, _ = console_env
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("STATE_SIGNING_KEY", "staging-key-1234567890")

    assert client.get("/api/v1/auth/mock-personas").status_code == 404
    assert client.post("/api/v1/auth/mock-login", json={"persona": "mock-admin"}).status_code == 403
    assert client.get("/api/v1/auth/me", headers=_auth("mock-admin")).status_code == 401


def test_cookie_session_isolation_and_csrf_protection(console_env):
    client, _ = console_env
    # 1. Login via mock cookie as brand_admin
    login_resp = client.post("/api/v1/auth/mock-login", json={"persona": "mock-brand-admin"})
    assert login_resp.status_code == 200
    assert login_resp.json()["primary_role"] == "brand_administrator"
    csrf = client.cookies.get("ac_csrf_token")
    assert csrf

    # 2. Mutating request WITHOUT X-CSRF-Token must be rejected with 403
    no_csrf = client.post("/api/v1/console/brand/reset?env=development")
    assert no_csrf.status_code == 403

    # 3. Mutating request WITH mismatched X-CSRF-Token must be rejected with 403
    bad_csrf = client.post(
        "/api/v1/console/brand/reset?env=development",
        headers={"X-CSRF-Token": "wrong-token"},
    )
    assert bad_csrf.status_code == 403

    # 4. Mutating request WITH valid X-CSRF-Token succeeds
    ok_resp = client.post(
        "/api/v1/console/brand/reset?env=development",
        headers={"X-CSRF-Token": csrf},
    )
    assert ok_resp.status_code == 200

    # 5. Logout revokes session and clears cookies
    out = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
    assert out.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_entra_oidc_pkce_flow_and_jwks_kid_rotation(console_env, monkeypatch):
    client, _ = console_env
    monkeypatch.setenv("ADMIN_CONSOLE_TENANT_ID", "tenant-abc")
    monkeypatch.setenv("ADMIN_CONSOLE_CLIENT_ID", "client-console-xyz")
    monkeypatch.setenv("ADMIN_CONSOLE_API_AUDIENCE", "client-console-xyz")
    monkeypatch.setenv("ADMIN_CONSOLE_REDIRECT_URI", "http://localhost:8010/api/v1/auth/callback")

    priv_pem, jwk_v2 = _generate_rsa_jwk(kid="rotated-kid-2")
    jwk_v1 = {**jwk_v2, "kid": "old-kid-1"}
    jwks_calls = {"count": 0}

    # Step 1: Start PKCE login (open redirect must be sanitized to '/')
    login_resp = client.get(
        "/api/v1/auth/login?return_to=https://evil.example/phish",
        follow_redirects=False,
    )
    assert login_resp.status_code == 302
    auth_url = urlparse(login_resp.headers["location"])
    qs = parse_qs(auth_url.query)
    assert qs["code_challenge_method"] == ["S256"]
    state = qs["state"][0]

    # Decode nonce from signed cookie isn't needed; issue id_token on mock token endpoint
    # using the nonce stored in ac_oidc_state cookie payload!
    cookie_val = login_resp.cookies.get("ac_oidc_state")
    raw_b64 = cookie_val.split(".")[0]
    padded = raw_b64 + "=" * (-len(raw_b64) % 4)
    nonce = json.loads(base64.urlsafe_b64decode(padded))["nonce"]

    old_token = jwt.encode(
        {
            "iss": "https://login.microsoftonline.com/tenant-abc/v2.0",
            "aud": "client-console-xyz",
            "tid": "tenant-abc",
            "oid": "entra-oid-00",
            "preferred_username": "entra.op@research-org.ca",
            "name": "Entra Operator",
            "roles": ["service_operator"],
            "exp": 4102444800,
        },
        priv_pem,
        algorithm="RS256",
        headers={"kid": "old-kid-1"},
    )
    id_token = jwt.encode(
        {
            "iss": "https://login.microsoftonline.com/tenant-abc/v2.0",
            "aud": "client-console-xyz",
            "tid": "tenant-abc",
            "oid": "entra-oid-99",
            "preferred_username": "entra.op@research-org.ca",
            "name": "Entra Operator",
            "nonce": nonce,
            "roles": ["service_operator"],
            "exp": 4102444800,
        },
        priv_pem,
        algorithm="RS256",
        headers={"kid": "rotated-kid-2"},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/v2.0/token"):
            assert "code_verifier=" in request.content.decode("utf-8")
            return httpx.Response(200, json={"id_token": id_token, "access_token": id_token})
        if request.url.path.endswith("/discovery/v2.0/keys"):
            jwks_calls["count"] += 1
            # First call returns old kid, second (forced refresh on kid miss) returns rotated kid!
            if jwks_calls["count"] == 1:
                return httpx.Response(200, json={"keys": [jwk_v1]})
            return httpx.Response(200, json={"keys": [jwk_v2]})
        return httpx.Response(404)

    set_http_client_factory(lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    # Seed JWKS cache with old-kid-1, then rotate to rotated-kid-2 during OIDC callback
    assert client.get("/api/v1/auth/me", headers=_auth(old_token)).status_code == 200

    cb = client.get(
        f"/api/v1/auth/callback?code=authcode-123&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert cb.headers["location"] == "/"  # Open redirect sanitized!
    assert jwks_calls["count"] == 2  # Rotated JWKS fetched on kid miss

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "entra.op@research-org.ca"
    assert "service_operator" in me.json()["roles"]


def test_strict_4_role_rbac_allowed_and_denied_matrix(console_env):
    client, _ = console_env

    brand_payload = {
        "company_name": "Acme Research",
        "logo_url": "/logo-mark.svg",
        "logo_alt_en": "Acme",
        "logo_alt_fr": "Acme",
        "default_theme_mode": "light",
        "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
        "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    }
    dataset_payload = {
        "catalog": "main",
        "schema": "finance",
        "table": "budgets",
        "classification": "internal",
        "allowed_columns": ["id"],
    }
    workload_payload = {
        "entra_app_id": "app-99",
        "uc_principal": "sp_99",
        "allowed_datasets": ["main.finance.budgets"],
    }

    # Unauthenticated blocked everywhere
    assert client.get("/api/v1/console/overview?env=development").status_code == 401
    assert client.post("/api/v1/console/actions/portal/pbi-sync?env=development").status_code == 401

    # 1. operations_viewer: reads allowed, ALL writes denied (403)
    assert client.get("/api/v1/console/environments", headers=_auth("mock-ops-viewer")).status_code == 200
    assert client.get("/api/v1/console/overview?env=development", headers=_auth("mock-ops-viewer")).status_code == 200
    assert client.get("/api/v1/console/audit?env=development", headers=_auth("mock-ops-viewer")).status_code == 200

    for method, url, body in [
        ("POST", "/api/v1/console/actions/portal/pbi-sync?env=development", None),
        ("POST", "/api/v1/console/actions/dictionary/sync?env=development", None),
        ("POST", "/api/v1/console/actions/dictionary/sync/retry/j1?env=development", None),
        ("POST", "/api/v1/console/actions/dictionary/groups-cache/flush?env=development", None),
        ("POST", "/api/v1/console/actions/table-api/exports/exp-001/cancel?env=development", None),
        ("POST", "/api/v1/console/brand/preview?env=development", brand_payload),
        ("POST", "/api/v1/console/brand/publish?env=development", brand_payload),
        ("POST", "/api/v1/console/brand/restore/1?env=development", None),
        ("POST", "/api/v1/console/brand/reset?env=development", None),
        ("PUT", "/api/v1/console/access-requests/req-1?env=development", {"status": "approved"}),
        ("POST", "/api/v1/console/table-api/datasets?env=development", dataset_payload),
        ("POST", "/api/v1/console/table-api/workloads?env=development", workload_payload),
        ("PUT", "/api/v1/console/table-api/quotas?env=development", {"warehouse_max_concurrency": 10}),
    ]:
        resp = client.request(method, url, json=body, headers=_auth("mock-ops-viewer"))
        assert resp.status_code == 403, f"operations_viewer should be blocked on {method} {url}"

    # 2. brand_administrator: brand allowed, sync & access approvals blocked (403)
    assert (
        client.post(
            "/api/v1/console/brand/publish?env=development",
            json=brand_payload,
            headers=_auth("mock-brand-admin"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/console/actions/dictionary/sync?env=development",
            headers=_auth("mock-brand-admin"),
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/v1/console/access-requests/req-1?env=development",
            json={"status": "approved"},
            headers=_auth("mock-brand-admin"),
        ).status_code
        == 403
    )

    # 3. service_operator: sync/cache/export-cancel allowed, brand & access blocked (403)
    assert (
        client.post(
            "/api/v1/console/actions/portal/pbi-sync?env=development",
            headers=_auth("mock-service-operator"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/console/brand/publish?env=development",
            json=brand_payload,
            headers=_auth("mock-service-operator"),
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/console/table-api/datasets?env=development",
            json=dataset_payload,
            headers=_auth("mock-service-operator"),
        ).status_code
        == 403
    )

    # 4. access_approver: access/datasets/workloads/quotas allowed, sync & brand blocked (403)
    assert (
        client.put(
            "/api/v1/console/access-requests/req-1?env=development",
            json={"status": "approved"},
            headers=_auth("mock-access-approver"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/console/actions/dictionary/groups-cache/flush?env=development",
            headers=_auth("mock-access-approver"),
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/console/brand/reset?env=development",
            headers=_auth("mock-access-approver"),
        ).status_code
        == 403
    )

    # 5. admin: superset allowed across all categories
    assert (
        client.post(
            "/api/v1/console/actions/dictionary/sync?env=development",
            headers=_auth("mock-admin"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/console/brand/reset?env=development",
            headers=_auth("mock-admin"),
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/v1/console/table-api/quotas?env=development",
            json={"warehouse_max_concurrency": 25},
            headers=_auth("mock-admin"),
        ).status_code
        == 200
    )


def test_environment_allowed_roles_scope_enforcement(console_env, tmp_path, monkeypatch):
    client, sim = console_env
    sim.environment = "production"
    cfg_file = tmp_path / "restricted_envs.yaml"
    cfg_file.write_text(
        """
environments:
  production:
    label_en: Production
    label_fr: Production
    portal_url: http://localhost:8000
    dictionary_api_url: http://localhost:8080
    table_data_api_url: http://localhost:8090
    allowed_roles:
      - operations_viewer
      - admin
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("ENVIRONMENTS_CONFIG", str(cfg_file))

    # service_operator is NOT in production.allowed_roles -> 403 BEFORE dispatch!
    resp = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=production",
        headers=_auth("mock-service-operator"),
    )
    assert resp.status_code == 403

    # admin IS in production.allowed_roles -> succeeds
    resp_admin = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=production",
        headers=_auth("mock-admin"),
    )
    assert resp_admin.status_code == 200
