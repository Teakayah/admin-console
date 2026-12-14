"""Security regression tests for admin-console vulnerability remediations."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from jsonschema import ValidationError, validate

from src import auth as auth_mod
from src import platform_auth
from src.config import EnvironmentConfig
from src.http_client import set_http_client_factory


def _make_rsa_pair():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pub_nums = priv.public_key().public_numbers()

    def _b64u(val: int) -> str:
        import base64

        raw = val.to_bytes((val.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    jwk = {"kty": "RSA", "kid": "k1", "use": "sig", "n": _b64u(pub_nums.n), "e": _b64u(pub_nums.e)}
    return pem, jwk


@pytest.mark.anyio
async def test_downstream_bearer_rejects_plaintext_or_missing_platform_auth_in_non_dev(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    monkeypatch.delenv("PLATFORM_AUTH_ENABLED", raising=False)
    user = auth_mod.AuthenticatedUser(
        oid="u1", email="op@org.ca", name="Op", roles=["service_operator"], raw_token="raw-jwt"
    )
    env_http = EnvironmentConfig(
        name="staging",
        label_en="Staging",
        label_fr="Staging",
        portal_url="http://portal.internal",
        dictionary_api_url="https://dict.internal",
        table_data_api_url="https://table.internal",
        delegated_scopes={"portal": "api://portal/Portal.Access"},
    )
    with pytest.raises(HTTPException) as exc1:
        await platform_auth.downstream_bearer(user, env_http, "portal")
    assert exc1.value.status_code == 503

    env_https = EnvironmentConfig(
        name="staging",
        label_en="Staging",
        label_fr="Staging",
        portal_url="https://portal.internal",
        dictionary_api_url="https://dict.internal",
        table_data_api_url="https://table.internal",
        delegated_scopes={"portal": "api://portal/Portal.Access"},
    )
    with pytest.raises(HTTPException) as exc2:
        await platform_auth.downstream_bearer(user, env_https, "portal")
    assert exc2.value.status_code == 503


@pytest.mark.anyio
async def test_validate_jwt_token_rejects_oidc_id_token_and_avoids_mutating_shared_validator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_mod.reset_jwks_cache()
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    monkeypatch.delenv("PLATFORM_AUTH_ENABLED", raising=False)
    monkeypatch.setenv("ADMIN_CONSOLE_TENANT_ID", "t-1")
    monkeypatch.setenv("ADMIN_CONSOLE_CLIENT_ID", "cid-1")
    monkeypatch.setenv("ADMIN_CONSOLE_API_AUDIENCE", "api://console")

    pem, jwk = _make_rsa_pair()
    set_http_client_factory(
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"keys": [jwk]})
            )
        )
    )
    id_tok = jwt.encode(
        {
            "iss": "https://login.microsoftonline.com/t-1/v2.0",
            "aud": "cid-1",
            "tid": "t-1",
            "oid": "u1",
            "preferred_username": "u1@org.ca",
            "nonce": "nonce-123",
            "roles": ["service_operator"],
            "exp": 4102444800,
        },
        pem,
        algorithm="RS256",
        headers={"kid": "k1"},
    )
    try:
        with pytest.raises(HTTPException) as exc:
            await auth_mod.validate_jwt_token(id_tok)
        assert exc.value.status_code == 401
        shared = auth_mod._get_validator("t-1", ("api://console", "cid-1"))
        assert shared._http_client is None
    finally:
        set_http_client_factory(None)
        auth_mod.reset_jwks_cache()


def test_helm_schema_requires_redis_tls_in_staging_and_cd_explicit_secrets() -> None:
    root = Path(__file__).resolve().parents[1]
    schema = json.loads((root / "charts" / "admin-console" / "values.schema.json").read_text(encoding="utf-8"))
    import yaml

    vals = yaml.safe_load((root / "charts" / "admin-console" / "values.yaml").read_text(encoding="utf-8"))
    vals["environment"] = "staging"
    vals["redis"]["tls"]["enabled"] = False
    with pytest.raises(ValidationError):
        validate(instance=vals, schema=schema)

    cd = (root / ".github" / "workflows" / "cd.yml").read_text(encoding="utf-8")
    assert "secrets: inherit" not in cd
    assert "id-token: write" not in cd
