"""Liveness and readiness probes for the Internal Admin Console."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from src.config import get_environment, load_environments_registry
from src.store import get_store

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def liveness():
    """Return basic liveness status."""
    return {"status": "ok", "service": "admin-console"}


@router.get("/ready")
async def readiness():
    """Verify environment registry, Redis connectivity, and StateStore are operational."""
    try:
        envs = load_environments_registry()
        store = get_store()
        if not store.redis.ping():
            raise RuntimeError("Redis ping returned False")
        if get_environment() != "development" and store.db_manager.snapshot_path is None and not store.reload_snapshot():
            raise RuntimeError("The audit snapshot has not been published yet.")
        store.list_audit_events(limit=1)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Not ready: {type(exc).__name__}",
        ) from exc
    return {
        "status": "ready",
        "service": "admin-console",
        "environment": get_environment(),
        "configured_environments": list(envs.keys()),
    }
