"""Shared Entra browser sign-in and per-destination delegated credentials."""

import hashlib
import hmac
import os
import re
from pathlib import Path

import httpx
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from src.config import (
    get_api_audience, get_client_id, get_client_secret, get_environment, get_redirect_uri, get_tenant_id,
    is_mock_auth_enabled, platform_auth_enabled,
)
from src.http_client import get_async_client


def browser_auth():
    if not platform_auth_enabled():
        return None
    from platform_core.browser_auth import configure_browser_auth

    return configure_browser_auth(
        "admin-console", get_tenant_id(), get_client_id(), get_client_secret(), get_redirect_uri(),
        csrf_cookie="ac_csrf_token",
    )


async def downstream_bearer(user, environment, service: str) -> str:
    if get_environment() != "development" and not environment.service_url(service).startswith("https://"):
        raise HTTPException(503, "An HTTPS service URL is required for delegated access.")
    auth = browser_auth()
    if auth is None:
        if get_environment() != "development":
            raise HTTPException(503, "Platform delegated authentication is required outside development.")
        return user.raw_token or ""
    scope = environment.delegated_scopes.get(service)
    if not scope:
        raise HTTPException(503, "Delegated access is not configured for this service and environment.")
    if user.browser_session_id:
        result = await run_in_threadpool(
            auth.manager.acquire_token_silent, user.browser_session_id, (scope,), expected_oid=user.oid
        )
    elif user.raw_token:
        from platform_core.auth import AuthError, EntraJWTValidator

        issuer = EntraJWTValidator(
            tenant_id=get_tenant_id(), allowed_audiences=[get_api_audience()],
            client_id=get_client_id(), client_secret=get_client_secret(),
        )
        try:
            result = await issuer.exchange_obo_token(user.raw_token, (scope,))
        except AuthError:
            result = None
    else:
        result = None
    if not result:
        raise HTTPException(403, "A delegated token for this service could not be acquired.")
    return result["access_token"]


async def portal_demo_session(request, *, logout: bool = False) -> str | None:
    """Accept the existing Portal demo session only for the admin persona."""
    base_url = os.getenv("DD_DEMO_HANDOFF_PORTAL_URL", "").rstrip("/")
    secret_file = os.getenv("DD_DEMO_HANDOFF_SECRET_FILE", "")
    session = request.cookies.get("dd_portal_session", "")
    if not (
        is_mock_auth_enabled() and base_url and secret_file
        and re.fullmatch(r"demo-session-[A-Za-z0-9_-]{43}", session)
    ):
        return None
    try:
        key = Path(secret_file).read_text(encoding="ascii").strip()
        if len(key) < 32:
            return None
        csrf = hmac.new(key.encode(), f"admin-console:csrf:{session}".encode(), hashlib.sha256).hexdigest()
        async with get_async_client(base_url=base_url, timeout=3.0) as client:
            headers = {"X-Demo-Handoff-Key": key}
            payload = {"session": session}
            check = await client.post("/api/v1/auth/demo-session", json=payload, headers=headers)
            if check.status_code != 200 or check.json().get("persona") != "admin":
                return None
            if logout:
                if not hmac.compare_digest(csrf, request.headers.get("X-CSRF-Token", "")):
                    raise HTTPException(403, "Missing or invalid CSRF token.")
                result = await client.post("/api/v1/auth/demo-session/logout", json=payload, headers=headers)
                if result.is_error:
                    raise HTTPException(503, "Portal demo sign-out could not be completed.")
        return csrf
    except (OSError, UnicodeError, ValueError, httpx.HTTPError):
        if logout:
            raise HTTPException(503, "Portal demo sign-out could not be completed.") from None
        return None
