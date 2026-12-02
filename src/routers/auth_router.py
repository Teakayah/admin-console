"""Entra ID OIDC PKCE BFF routes, session cookies, CSRF bootstrap, and dev mock login."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from platform_core.auth import sanitize_return_to as _sanitize_return_to
from starlette.concurrency import run_in_threadpool

from src.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    AuthenticatedUser,
    get_current_user,
    list_mock_personas,
    new_session_credentials,
    resolve_mock_persona,
    try_get_optional_user,
    validate_jwt_token,
)
from src.config import (
    get_client_id,
    get_client_secret,
    get_environment,
    get_redirect_uri,
    get_session_ttl_seconds,
    get_state_signing_key,
    get_tenant_id,
    is_mock_auth_enabled,
    load_environments_registry,
)
from src.http_client import get_async_client
from src.models import MockLoginRequest, MockPersona, UserProfile
from src.platform_auth import browser_auth, portal_demo_session
from src.store import get_store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_OIDC_STATE_COOKIE = "ac_oidc_state"
_OIDC_STATE_TTL = 300


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _sign_oidc_state(payload: dict) -> str:
    raw = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64url(hmac.new(get_state_signing_key(), raw.encode("ascii"), hashlib.sha256).digest())
    return f"{raw}.{sig}"


def _verify_oidc_state(cookie_val: str, expected_state: str) -> dict:
    if not cookie_val or "." not in cookie_val:
        raise ValueError("Missing or malformed OIDC state cookie.")
    raw, sig = cookie_val.rsplit(".", 1)
    expected_sig = _b64url(
        hmac.new(get_state_signing_key(), raw.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig, expected_sig):
        raise ValueError("Invalid OIDC state signature.")
    padded = raw + "=" * (-len(raw) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    if not isinstance(payload, dict) or int(payload.get("exp", 0)) < int(time.time()):
        raise ValueError("Expired OIDC state.")
    cookie_state = str(payload.get("state", ""))
    if not cookie_state or not hmac.compare_digest(cookie_state, expected_state):
        raise ValueError("Mismatched OIDC state.")
    return payload


def _issue_session_cookies(
    response: Response, *, session_id: str, csrf_token: str, max_age: int
) -> None:
    is_secure = get_environment() != "development"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
        max_age=max_age,
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=is_secure,
        path="/",
        max_age=max_age,
    )


def _clear_session_cookies(response: Response) -> None:
    is_secure = get_environment() != "development"
    response.delete_cookie(SESSION_COOKIE_NAME, path="/", samesite="lax", secure=is_secure)
    response.delete_cookie(CSRF_COOKIE_NAME, path="/", samesite="lax", secure=is_secure)


def _allowed_envs_for_user(user: AuthenticatedUser) -> list[str]:
    registry = load_environments_registry()
    return [
        env_name
        for env_name, cfg in registry.items()
        if user.effective_roles_for_environment(cfg.roles_allowed_for(user.groups))
    ]


@router.get("/login")
async def login(return_to: Optional[str] = Query(default="/")):
    """Start Entra ID OIDC Authorization Code + PKCE flow."""
    auth = browser_auth()
    if auth is not None:
        return await run_in_threadpool(auth.login, return_to)
    tenant_id = get_tenant_id()
    client_id = get_client_id()
    if not tenant_id or not client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Entra ID OIDC client is not configured.",
        )

    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    safe_return = _sanitize_return_to(return_to)

    signed = _sign_oidc_state(
        {
            "state": state,
            "nonce": nonce,
            "verifier": verifier,
            "return_to": safe_return,
            "exp": int(time.time()) + _OIDC_STATE_TTL,
        }
    )

    params = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": get_redirect_uri(),
            "response_mode": "query",
            "scope": "openid profile email",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    authorize_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/authorize?{params}"
    resp = RedirectResponse(url=authorize_url, status_code=status.HTTP_302_FOUND)
    resp.set_cookie(
        key=_OIDC_STATE_COOKIE,
        value=signed,
        httponly=True,
        samesite="lax",
        secure=get_environment() != "development",
        path="/",
        max_age=_OIDC_STATE_TTL,
    )
    return resp


@router.get("/callback")
async def auth_callback(
    request: Request,
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
):
    """Verify OIDC PKCE callback, validate JWT, create isolated session, and set cookies."""
    if error:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=f"OIDC error: {error}")
    if not code or not state:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing code or state.")

    auth = browser_auth()
    if auth is not None:
        return await run_in_threadpool(auth.callback, request, code, state)
    cookie_val = request.cookies.get(_OIDC_STATE_COOKIE, "")
    try:
        state_payload = _verify_oidc_state(cookie_val, state)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    tenant_id = get_tenant_id()
    client_id = get_client_id()
    if not tenant_id or not client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Entra ID OIDC client is not configured.",
        )

    token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    form_data = {
        "client_id": client_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": get_redirect_uri(),
        "code_verifier": state_payload["verifier"],
    }
    client_secret = get_client_secret()
    if client_secret:
        form_data["client_secret"] = client_secret

    async with get_async_client(timeout=10.0) as client:
        token_resp = await client.post(token_url, data=form_data)
    if token_resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Failed to exchange authorization code.",
        )

    token_json = token_resp.json()
    raw_token = token_json.get("id_token") or token_json.get("access_token")
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token response missing id_token/access_token.",
        )

    user = await validate_jwt_token(raw_token, expected_nonce=state_payload.get("nonce"))
    old_session = request.cookies.get(SESSION_COOKIE_NAME)
    if old_session:
        get_store().delete_session(old_session)
    session_id, csrf_token = new_session_credentials()
    ttl = get_session_ttl_seconds()
    get_store().create_session(
        session_id=session_id,
        oid=user.oid,
        email=user.email,
        name=user.name,
        roles=list(user.roles),
        groups=list(user.groups),
        raw_token=token_json.get("access_token") or raw_token,
        csrf_token=csrf_token,
        auth_mode="entra",
        ttl_seconds=ttl,
    )

    resp = RedirectResponse(
        url=_sanitize_return_to(state_payload.get("return_to")),
        status_code=status.HTTP_302_FOUND,
    )
    resp.delete_cookie(
        _OIDC_STATE_COOKIE,
        path="/",
        samesite="lax",
        secure=get_environment() != "development",
    )
    _issue_session_cookies(resp, session_id=session_id, csrf_token=csrf_token, max_age=ttl)
    return resp


@router.get("/mock-personas", response_model=list[MockPersona])
async def get_mock_personas():
    """Return available development mock personas when ``ENVIRONMENT=development`` + ``ENABLE_MOCK_AUTH=true``."""
    if not is_mock_auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mock personas are disabled outside development mock mode.",
        )
    return list_mock_personas()


@router.post("/mock-login", response_model=UserProfile)
async def mock_login(payload: MockLoginRequest, response: Response):
    """Issue isolated HttpOnly session + CSRF cookies for a dev mock operator persona."""
    if not is_mock_auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Mock authentication is disabled.",
        )
    persona = resolve_mock_persona(payload.persona)
    if persona is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown mock persona.",
        )

    session_id, csrf_token = new_session_credentials()
    ttl = get_session_ttl_seconds()
    get_store().create_session(
        session_id=session_id,
        oid=f"oid-{persona['id']}",
        email=persona["email"],
        name=persona["name"],
        roles=list(persona["roles"]),
        groups=list(persona["groups"]),
        raw_token=persona["token"],
        csrf_token=csrf_token,
        auth_mode="mock",
        ttl_seconds=ttl,
    )
    _issue_session_cookies(response, session_id=session_id, csrf_token=csrf_token, max_age=ttl)

    user = AuthenticatedUser(
        oid=f"oid-{persona['id']}",
        email=persona["email"],
        name=persona["name"],
        roles=list(persona["roles"]),
        groups=list(persona["groups"]),
        raw_token=persona["token"],
        csrf_token=csrf_token,
        auth_via="cookie",
        auth_mode="mock",
    )
    return user.to_profile(_allowed_envs_for_user(user))


@router.get("/me", response_model=UserProfile)
async def get_me(user: AuthenticatedUser = Depends(get_current_user)):
    """Return the authenticated operator's profile, roles, and allowed environments."""
    return user.to_profile(_allowed_envs_for_user(user))


@router.get("/session-status")
async def get_session_status(user: Optional[AuthenticatedUser] = Depends(try_get_optional_user)):
    """Return unauthenticated-safe session status and whether mock auth is active."""
    return {
        "authenticated": user is not None,
        "mock_auth_enabled": is_mock_auth_enabled(),
        "environment": get_environment(),
        "entra_configured": bool(get_tenant_id() and get_client_id()),
        "user": user.to_profile(_allowed_envs_for_user(user)) if user else None,
    }


@router.post("/logout")
async def logout(request: Request, response: Response):
    """Revoke server-side session, clear cookies, and provide Entra RP-initiated logout URL."""
    auth = browser_auth()
    if auth is not None:
        logout_url = await run_in_threadpool(auth.sign_out, request, response)
        return {"status": "signed_out", "logout_url": logout_url}
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if session_id:
        sess = get_store().get_session(session_id)
        if sess is not None:
            csrf_hdr = request.headers.get("X-CSRF-Token") or ""
            if not hmac.compare_digest(csrf_hdr, sess["csrf_token"]):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Missing or invalid X-CSRF-Token.",
                )
            get_store().delete_session(session_id)
    else:
        if await portal_demo_session(request, logout=True):
            response.delete_cookie("dd_portal_session", path="/", samesite="lax")

    _clear_session_cookies(response)
    tenant_id = get_tenant_id()
    logout_url = None
    if tenant_id:
        logout_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/logout"
    return {"status": "signed_out", "logout_url": logout_url}
