"""Brand administrator action and token consumption endpoints."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile, status
from platform_ui.tokens import MAX_LOGO_BYTES, validate_logo_bytes

from src.auth import AuthenticatedUser, require_console_role
from src.correlation import get_request_correlation_id
from src.models import ActionDispatchResult, BrandPreviewRequest
from src.services.dispatcher import (
    clear_brand_cache,
    dispatch_mutating_action,
    fetch_active_brand_profile,
    proxy_scoped_read,
)

router = APIRouter()


@router.get("/brand/active")
async def get_active_brand(
    request: Request,
    env: str = Query(default="development", min_length=1, max_length=64),
):
    """Fetch active company branding tokens from Portal (with editorial default fallback)."""
    cid = get_request_correlation_id(request)
    return await fetch_active_brand_profile(env_name=env, correlation_id=cid)


@router.get("/brand/profiles")
async def list_brand_profiles(
    request: Request,
    env: Optional[str] = Query(default="development"),
    x_target_environment: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """List versioned brand profiles from Portal."""
    cid = get_request_correlation_id(request)
    return await proxy_scoped_read(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        downstream_path="/api/v1/admin/brand/profiles",
        correlation_id=cid,
    )


@router.post("/brand/preview", response_model=ActionDispatchResult)
async def preview_brand_profile(
    payload: BrandPreviewRequest,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Validate and preview brand tokens & WCAG AA contrast via Portal."""
    cid = get_request_correlation_id(request)
    return await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/preview",
        action_name="brand.preview",
        resource_label=f"portal:brand:preview:{payload.company_name}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(),
    )


@router.post("/brand/publish", response_model=ActionDispatchResult)
async def publish_brand_profile(
    payload: BrandPreviewRequest,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Publish a new active company brand profile via Portal."""
    cid = get_request_correlation_id(request)
    res = await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/publish",
        action_name="brand.publish",
        resource_label=f"portal:brand:publish:{payload.company_name}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
        payload=payload.model_dump(),
    )
    clear_brand_cache(env or x_target_environment)
    return res


@router.post("/brand/restore/{version}", response_model=ActionDispatchResult)
async def restore_brand_profile(
    version: int,
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Restore a previous brand profile version via Portal."""
    if version < 1:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid version.")
    cid = get_request_correlation_id(request)
    res = await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path=f"/api/v1/admin/brand/restore/{version}",
        action_name="brand.restore",
        resource_label=f"portal:brand:v{version}",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )
    clear_brand_cache(env or x_target_environment)
    return res


@router.post("/brand/reset", response_model=ActionDispatchResult)
async def reset_brand_profile(
    request: Request,
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Reset active brand profile to editorial defaults via Portal."""
    cid = get_request_correlation_id(request)
    res = await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/reset",
        action_name="brand.reset",
        resource_label="portal:brand:default",
        correlation_id=cid,
        idempotency_key=idempotency_key,
    )
    clear_brand_cache(env or x_target_environment)
    return res


@router.post("/brand/logo", response_model=ActionDispatchResult)
async def upload_brand_logo(
    request: Request,
    file: UploadFile = File(...),
    alt_en: str = Form(...),
    alt_fr: str = Form(...),
    env: Optional[str] = Query(default=None),
    x_target_environment: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
    user: AuthenticatedUser = Depends(require_console_role("brand_administrator")),
):
    """Forward a validated company logo to the target environment's brand store."""
    raw_bytes = await file.read(MAX_LOGO_BYTES + 1)
    if len(raw_bytes) > MAX_LOGO_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Logo exceeds the 256 KB limit.")
    try:
        mime = validate_logo_bytes(raw_bytes, alt_en=alt_en, alt_fr=alt_fr)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    res = await dispatch_mutating_action(
        env_param=env,
        header_target_env=x_target_environment,
        user=user,
        required_role="brand_administrator",
        service_key="portal",
        method="POST",
        downstream_path="/api/v1/admin/brand/logo",
        action_name="brand.logo_upload",
        resource_label="portal:brand:logo",
        correlation_id=get_request_correlation_id(request),
        idempotency_key=idempotency_key,
        payload={"alt_en": alt_en.strip(), "alt_fr": alt_fr.strip()},
        files={"file": ("logo", raw_bytes, mime)},
    )
    clear_brand_cache(env or x_target_environment)
    return res
