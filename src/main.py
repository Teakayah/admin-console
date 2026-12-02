"""FastAPI application entry point for the Private Internal Admin Console BFF."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from src.config import (
    BASE_DIR,
    get_allowed_origins,
    get_environment,
    validate_startup_config,
)
from src.correlation import CorrelationIdMiddleware
from src.platform_auth import browser_auth
from src.routers import actions, auth_router, health, overview
from src.store import get_store

_SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"x-xss-protection", b"0"),
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; "
        b"style-src 'self' 'unsafe-inline'; "
        b"font-src 'self' data:; "
        b"img-src 'self' data: https:; connect-src 'self'; "
        b"object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
    ),
    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
    (b"cache-control", b"no-store"),
]


class SecurityHeadersMiddleware:
    """ASGI middleware enforcing strict security headers on every response."""

    def __init__(self, app) -> None:
        self._app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def _patched_send(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {k.lower() for k, _ in headers}
                for hk, hv in _SECURITY_HEADERS:
                    if hk not in existing:
                        headers.append((hk, hv))
                if (
                    get_environment() == "production"
                    and b"strict-transport-security" not in existing
                ):
                    headers.append(
                        (
                            b"strict-transport-security",
                            b"max-age=31536000; includeSubDomains",
                        )
                    )
                message = {**message, "headers": headers}
            await send(message)

        await self._app(scope, receive, _patched_send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate fail-closed config and initialize StateStore on startup."""
    validate_startup_config()
    browser_auth()
    get_store()
    yield


app = FastAPI(
    title="Internal Admin Console",
    description=(
        "Private control plane for Data Portal, Data Dictionary API, and Table Data API "
        "operations, branding governance, and access stewardship."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(CorrelationIdMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

_allowed_origins = get_allowed_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=bool(_allowed_origins) and "*" not in _allowed_origins,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "X-CSRF-Token",
        "X-Correlation-ID",
        "X-Target-Environment",
        "Idempotency-Key",
    ],
    expose_headers=["X-Correlation-ID"],
)

app.include_router(health.router)
app.include_router(auth_router.router)
app.include_router(overview.router)
app.include_router(actions.router)

FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
FRONTEND_PUBLIC = BASE_DIR / "frontend" / "public"

if (FRONTEND_DIST / "assets").exists():
    app.mount(
        "/assets",
        StaticFiles(directory=str(FRONTEND_DIST / "assets")),
        name="assets",
    )


@app.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str):
    """Serve static frontend assets or SPA ``index.html``, keeping ``/api`` and ``/health`` JSON."""
    if (
        full_path == "api"
        or full_path.startswith("api/")
        or full_path == "health"
        or full_path.startswith("health/")
    ):
        return JSONResponse({"detail": "Not found"}, status_code=404)

    for base in (FRONTEND_DIST, FRONTEND_PUBLIC):
        resolved_base = base.resolve()
        candidate = (base / full_path).resolve()
        if full_path and candidate.is_relative_to(resolved_base) and candidate.is_file():
            return FileResponse(candidate)

    index_file = FRONTEND_DIST / "index.html"
    if index_file.exists():
        return FileResponse(index_file, media_type="text/html")

    return JSONResponse(
        {
            "status": "ok",
            "message": "Admin Console API running. Build frontend with scripts/build_frontend.mjs.",
        }
    )
