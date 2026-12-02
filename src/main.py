"""FastAPI application entry point for the Private Internal Admin Console BFF."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from platform_core.middleware import CorrelationIDMiddleware, SecurityHeadersMiddleware
from starlette.middleware.base import RequestResponseEndpoint

from src.config import get_allowed_origins, validate_startup_config
from src.platform_auth import browser_auth
from src.routers import actions, auth_router, health, overview
from src.store import get_store


class ConsoleSecurityHeadersMiddleware(SecurityHeadersMiddleware):
    """Extend ``platform_core.middleware.SecurityHeadersMiddleware`` with strict referrer/permissions headers."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ):
        response = await super().dispatch(request, call_next)
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate fail-closed config and initialize Redis/DuckDB StateStore on startup."""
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
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(CorrelationIDMiddleware)
app.add_middleware(ConsoleSecurityHeadersMiddleware)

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


@app.get("/", include_in_schema=False)
async def root():
    """Return service metadata pointing operators to the Streamlit UI and API health endpoints."""
    return JSONResponse(
        {
            "service": "admin-console",
            "version": "2.0.0",
            "ui": "streamlit (app.py)",
            "health": "/health/ready",
            "docs": "/docs",
        }
    )
