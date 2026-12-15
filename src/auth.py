"""Entra ID OIDC/PyJWT verification, dev mock personas, session isolation, CSRF, and 4-role RBAC."""
from __future__ import annotations

import hmac
import logging
import os
import secrets
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from fastapi import Depends, Header, HTTPException, Request, status
from platform_core.auth import (
    AuthError,
    AuthorizationError,
    EntraJWTValidator,
    IdentityProviderUnavailable,
)
from starlette.concurrency import run_in_threadpool

from src.config import (
    VALID_ROLES,
    get_api_audience,
    get_client_id,
    get_client_secret,
    get_role_group_map,
    get_tenant_id,
    is_mock_auth_enabled,
)
from src.http_client import get_async_client, get_custom_client_factory
from src.models import ConsoleRole, MockPersona, UserProfile
from src.platform_auth import browser_auth, portal_demo_session
from src.store import get_store

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "ac_session"
CSRF_COOKIE_NAME = "ac_csrf_token"

_validators: dict[tuple[str, tuple[str, ...]], EntraJWTValidator] = {}

# Ordered from most privileged/specific to base viewer for primary_role display.
_ROLE_PRECEDENCE: tuple[ConsoleRole, ...] = (
    "admin",
    "service_operator",
    "brand_administrator",
    "access_approver",
    "operations_viewer",
)

MOCK_PERSONAS: dict[str, dict] = {
    "mock-ops-viewer": {
        "id": "mock-ops-viewer",
        "token": "mock-ops-viewer",
        "label_en": "Operations Viewer",
        "label_fr": "Observateur des opérations",
        "name": "Maya Chen (Ops Viewer)",
        "email": "ops.viewer@research-org.ca",
        "roles": ["operations_viewer"],
        "groups": ["ops_viewer_group"],
        "description_en": "Read-only access to service health panels, freshness, and unified audit logs.",
        "description_fr": "Accès en lecture seule aux panneaux de santé, à la fraîcheur et aux journaux d'audit.",
    },
    "mock-service-operator": {
        "id": "mock-service-operator",
        "token": "mock-service-operator",
        "label_en": "Service Operator",
        "label_fr": "Opérateur de service",
        "name": "Liam Patel (Service Operator)",
        "email": "service.operator@research-org.ca",
        "roles": ["service_operator", "operations_viewer"],
        "groups": ["service_operator_group", "ops_viewer_group"],
        "description_en": "Trigger/retry syncs, flush Dictionary groups cache, and cancel Table API export jobs.",
        "description_fr": "Déclencher/relancer les synchronisations, vider le cache des groupes et annuler les exports.",
    },
    "mock-brand-admin": {
        "id": "mock-brand-admin",
        "token": "mock-brand-admin",
        "label_en": "Brand Administrator",
        "label_fr": "Administrateur de marque",
        "name": "Claire Moreau (Brand Admin)",
        "email": "brand.admin@research-org.ca",
        "roles": ["brand_administrator", "operations_viewer"],
        "groups": ["brand_admin_group", "ops_viewer_group"],
        "description_en": "Preview, publish, restore, and reset versioned company branding profiles.",
        "description_fr": "Prévisualiser, publier, restaurer et réinitialiser les profils de marque versionnés.",
    },
    "mock-access-approver": {
        "id": "mock-access-approver",
        "token": "mock-access-approver",
        "label_en": "Access Approver",
        "label_fr": "Approbateur d'accès",
        "name": "David Tremblay (Access Approver)",
        "email": "access.approver@research-org.ca",
        "roles": ["access_approver", "operations_viewer"],
        "groups": ["access_approver_group", "ops_viewer_group"],
        "description_en": "Approve Portal access requests and govern Table API datasets, workloads, and quotas.",
        "description_fr": "Approuver les demandes d'accès au portail et gérer jeux de données, charges et quotas.",
    },
    "mock-admin": {
        "id": "mock-admin",
        "token": "mock-admin",
        "label_en": "Platform Admin",
        "label_fr": "Administrateur plateforme",
        "name": "Alex Rivera (Platform Admin)",
        "email": "admin@research-org.ca",
        "roles": ["admin", "operations_viewer", "service_operator", "brand_administrator", "access_approver"],
        "groups": [
            "admin_group",
            "ops_viewer_group",
            "service_operator_group",
            "brand_admin_group",
            "access_approver_group",
        ],
        "description_en": "Full superset access across operations, branding, access approvals, and API governance.",
        "description_fr": "Accès complet aux opérations, à la marque, aux approbations d'accès et à la gouvernance API.",
    },
}

_PERSONA_ALIASES: dict[str, str] = {
    "ops-viewer": "mock-ops-viewer",
    "operations_viewer": "mock-ops-viewer",
    "service-operator": "mock-service-operator",
    "service_operator": "mock-service-operator",
    "brand-admin": "mock-brand-admin",
    "brand_administrator": "mock-brand-admin",
    "access-approver": "mock-access-approver",
    "access_approver": "mock-access-approver",
    "admin": "mock-admin",
}


@dataclass
class AuthenticatedUser:
    """Resolved operator identity, scoped Console roles, and authentication channel."""

    oid: str
    email: str
    name: str
    roles: list[ConsoleRole] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    raw_token: Optional[str] = None
    csrf_token: Optional[str] = None
    auth_via: str = "bearer"
    auth_mode: str = "entra"
    browser_session_id: Optional[str] = field(default=None, repr=False)

    @property
    def primary_role(self) -> ConsoleRole:
        for role in _ROLE_PRECEDENCE:
            if role in self.roles:
                return role
        return "operations_viewer"

    def has_role(self, required_role: ConsoleRole) -> bool:
        """Check whether caller satisfies ``required_role`` (``admin`` is superset)."""
        if "admin" in self.roles:
            return True
        if required_role == "operations_viewer":
            return any(r in VALID_ROLES for r in self.roles)
        return required_role in self.roles

    def effective_roles_for_environment(
        self, allowed_roles: tuple[str, ...] | list[str]
    ) -> list[ConsoleRole]:
        """Intersect caller's roles with the target environment's ``allowed_roles``."""
        allowed = set(allowed_roles)
        return [r for r in self.roles if r in allowed]

    def can_perform_in_environment(
        self, required_role: ConsoleRole, allowed_roles: tuple[str, ...] | list[str]
    ) -> bool:
        """Verify caller holds ``required_role`` (or ``admin``) allowed by ``allowed_roles``."""
        allowed = set(allowed_roles)
        if "admin" in self.roles and "admin" in allowed:
            return True
        if required_role == "operations_viewer":
            return any(r in allowed for r in self.roles)
        return required_role in self.roles and required_role in allowed

    def to_profile(self, allowed_environments: list[str]) -> UserProfile:
        return UserProfile(
            oid=self.oid,
            email=self.email,
            name=self.name,
            roles=self.roles,
            primary_role=self.primary_role,
            groups=self.groups,
            allowed_environments=allowed_environments,
            csrf_token=self.csrf_token,
            auth_mode=self.auth_mode,
        )


def resolve_mock_persona(identifier: str) -> Optional[dict]:
    """Look up a development mock persona by token or short alias."""
    key = _PERSONA_ALIASES.get(identifier, identifier)
    return MOCK_PERSONAS.get(key)


def list_mock_personas() -> list[MockPersona]:
    """List all dev mock personas for sign-in UI."""
    return [
        MockPersona(
            id=p["id"],
            token=p["token"],
            label_en=p["label_en"],
            label_fr=p["label_fr"],
            name=p["name"],
            email=p["email"],
            roles=p["roles"],
            description_en=p["description_en"],
            description_fr=p["description_fr"],
        )
        for p in MOCK_PERSONAS.values()
    ]


def reset_jwks_cache() -> None:
    """Clear cached EntraJWKS validators (for tests)."""
    _validators.clear()


def _get_validator(tenant_id: str, audiences: tuple[str, ...]) -> EntraJWTValidator:
    key = (tenant_id, audiences)
    validator = _validators.get(key)
    if validator is None:
        validator = EntraJWTValidator(
            tenant_id=tenant_id,
            allowed_audiences=audiences,
            client_id=get_client_id(),
            client_secret=get_client_secret(),
        )
        _validators[key] = validator
    return validator


def _extract_roles_from_claims(claims: dict) -> tuple[list[ConsoleRole], list[str]]:
    """Derive scoped Console roles from Entra ``roles`` claim and ``groups`` membership."""
    raw_roles = claims.get("roles") or []
    if isinstance(raw_roles, str):
        raw_roles = [raw_roles]
    raw_groups = claims.get("groups") or []
    if isinstance(raw_groups, str):
        raw_groups = [raw_groups]

    group_set = {str(g) for g in raw_groups}
    role_map = get_role_group_map()

    resolved: list[ConsoleRole] = []
    for role in VALID_ROLES:
        if role in raw_roles or not role_map.get(role, set()).isdisjoint(group_set):
            resolved.append(role)  # type: ignore[arg-type]

    if resolved and "operations_viewer" not in resolved:
        resolved.append("operations_viewer")
    return resolved, sorted(group_set)


def _resolve_mock_jwt_user(token: str) -> AuthenticatedUser | None:
    """Resolve a dev mock persona token when mock auth is enabled."""
    if not is_mock_auth_enabled():
        return None
    persona = resolve_mock_persona(token)
    if persona is None:
        return None
    return AuthenticatedUser(
        oid=f"oid-{persona['id']}",
        email=persona["email"],
        name=persona["name"],
        roles=list(persona["roles"]),
        groups=list(persona["groups"]),
        raw_token=token,
        auth_via="bearer",
        auth_mode="mock",
    )


async def _decode_with_validator(validator: Any, token: str) -> Any:
    """Validate JWT using custom HTTPX factory if configured (without mutating shared validator)."""
    custom_factory = get_custom_client_factory()
    try:
        if custom_factory is not None:
            async with get_async_client(timeout=5.0) as client:
                scoped_validator = EntraJWTValidator(
                    tenant_id=validator.tenant_id,
                    allowed_audiences=validator.allowed_audiences,
                    client_id=validator.client_id,
                    client_secret=validator.client_secret,
                    jwks_uri=validator.jwks_uri,
                    http_client=client,
                )
                return await scoped_validator.validate_token(token)
        return await validator.validate_token(token)
    except IdentityProviderUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity provider keys unavailable.",
        ) from exc
    except (AuthError, AuthorizationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc


async def validate_jwt_token(
    token: str, *, expected_nonce: Optional[str] = None
) -> AuthenticatedUser:
    """Validate an Entra ID RS256 JWT via ``EntraJWTValidator`` (or dev mock token)."""
    mock_user = _resolve_mock_jwt_user(token)
    if mock_user is not None:
        return mock_user

    tenant_id = get_tenant_id()
    audience = get_api_audience() or get_client_id()
    if not tenant_id or not audience:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Entra authentication is not configured.",
        )

    valid_audiences = tuple(sorted({a for a in (audience, get_client_id()) if a}))
    principal = await _decode_with_validator(_get_validator(tenant_id, valid_audiences), token)
    claims = principal.raw_claims

    if browser_auth() is not None:
        scope = os.getenv("PLATFORM_AUTH_API_SCOPE", "Console.Access")
        if claims.get("tid") != tenant_id or scope not in str(claims.get("scp") or "").split():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid delegated Console access token required.",
            )
    elif expected_nonce is None:
        scope = os.getenv("PLATFORM_AUTH_API_SCOPE", "Console.Access")
        scp_tokens = set(str(claims.get("scp") or "").split())
        raw_roles = claims.get("roles") or []
        if claims.get("nonce") or (scope not in scp_tokens and not raw_roles):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid Console API access token required (ID tokens are rejected).",
            )

    if expected_nonce is not None:
        token_nonce = str(claims.get("nonce") or "")
        if not token_nonce or not hmac.compare_digest(token_nonce, expected_nonce):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="OIDC token nonce mismatch.",
            )

    roles, groups = _extract_roles_from_claims(claims)
    if not roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Caller does not hold any Admin Console role.",
        )

    oid = str(claims.get("oid") or claims.get("sub") or principal.oid)
    email = str(
        claims.get("preferred_username") or claims.get("upn") or claims.get("email") or principal.email
    )
    name = str(claims.get("name") or principal.name or email or oid)
    if not oid or not email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing required identity claims (oid/email).",
        )

    return AuthenticatedUser(
        oid=oid,
        email=email,
        name=name,
        roles=roles,
        groups=groups,
        raw_token=token,
        auth_via="bearer",
        auth_mode="entra",
    )


def _enforce_csrf_if_cookie(request: Request, user: AuthenticatedUser) -> None:
    """Require ``X-CSRF-Token`` matching session CSRF token on cookie-backed mutations."""
    if user.auth_via != "cookie":
        return
    if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
        return
    header_token = request.headers.get("X-CSRF-Token") or ""
    expected = user.csrf_token or ""
    if not expected or not header_token or not hmac.compare_digest(header_token, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid X-CSRF-Token.",
        )


async def get_current_user(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> AuthenticatedUser:
    """Authenticate caller from Bearer token, ``BrowserAuth`` Redis session, or ``ac_session``."""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Empty bearer token.",
            )
        return await validate_jwt_token(token)

    auth = browser_auth()
    if auth is not None:
        session_id = request.cookies.get(auth.session_cookie, "")
        record = await run_in_threadpool(auth.manager.get_session, session_id)
        if not record:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired or invalid.",
            )
        record["groups"] = await auth.groups(record)
        roles, groups = _extract_roles_from_claims(record)
        if not roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Caller does not hold any Admin Console role.",
            )
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not await run_in_threadpool(
            auth.manager.verify_csrf_token, session_id, request.headers.get("X-CSRF-Token")
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing or invalid CSRF token.",
            )
        return AuthenticatedUser(
            oid=record["oid"],
            email=record["email"],
            name=record["name"],
            roles=roles,
            groups=groups,
            auth_via="cookie",
            browser_session_id=session_id,
        )

    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if session_id:
        sess = get_store().get_session(session_id)
        if sess is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired or invalid.",
            )
        user = AuthenticatedUser(
            oid=sess["oid"],
            email=sess["email"],
            name=sess["name"],
            roles=list(sess["roles"]),
            groups=list(sess["groups"]),
            raw_token=sess.get("raw_token"),
            csrf_token=sess["csrf_token"],
            auth_via="cookie",
            auth_mode=sess.get("auth_mode", "entra"),
        )
        _enforce_csrf_if_cookie(request, user)
        return user

    csrf = await portal_demo_session(request)
    if csrf:
        user = await validate_jwt_token("mock-admin")
        user.auth_via = "cookie"
        user.csrf_token = csrf
        _enforce_csrf_if_cookie(request, user)
        return user

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
    )


async def try_get_optional_user(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> Optional[AuthenticatedUser]:
    """Best-effort authentication returning ``None`` when unauthenticated."""
    try:
        return await get_current_user(request, authorization=authorization)
    except HTTPException:
        return None


def require_console_role(required_role: ConsoleRole) -> Callable[..., AuthenticatedUser]:
    """FastAPI dependency enforcing one of the 4 scoped Console roles (or ``admin``)."""

    async def _dependency(
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> AuthenticatedUser:
        if not user.has_role(required_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{required_role}' is required for this operation.",
            )
        return user

    return _dependency


def require_any_console_role(*allowed_roles: ConsoleRole) -> Callable[..., AuthenticatedUser]:
    """FastAPI dependency enforcing at least one role from ``allowed_roles`` (or ``admin``)."""

    async def _dependency(
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> AuthenticatedUser:
        if not any(user.has_role(role) for role in allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"One of roles {', '.join(allowed_roles)} is required for this operation.",
            )
        return user

    return _dependency


def new_session_credentials() -> tuple[str, str]:
    """Generate cryptographic ``(session_id, csrf_token)`` pair."""
    return secrets.token_urlsafe(32), secrets.token_urlsafe(32)
