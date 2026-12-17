"""FastAPI application entry point for the Private Internal Admin Console BFF."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from platform_core.middleware import register_brand_asset_routes, register_platform_middleware
from platform_ui.icons import FAVICON_PATH, LOGO_MARK_RAW_SVG

from src.config import get_allowed_origins, validate_startup_config
from src.platform_auth import browser_auth
from src.http_client import monitoring_lifespan
from src.routers import actions, auth_router, health, overview
from src.store import get_store


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate fail-closed config and initialize Redis/DuckDB StateStore on startup."""
    validate_startup_config()
    browser_auth()
    get_store()
    app.openapi()
    async with monitoring_lifespan():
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

register_platform_middleware(
    app,
    allowed_origins=get_allowed_origins(),
    referrer_policy="strict-origin-when-cross-origin",
    permissions_policy="geolocation=(), microphone=(), camera=()",
)
register_brand_asset_routes(app, favicon_path=FAVICON_PATH, logo_svg=LOGO_MARK_RAW_SVG)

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
