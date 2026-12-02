"""Runtime configuration, environment service registry, and startup validation."""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent

VALID_ROLES = (
    "operations_viewer",
    "service_operator",
    "brand_administrator",
    "access_approver",
    "admin",
)

_EPHEMERAL_DEV_KEY = secrets.token_bytes(32)
_DEV_DEFAULT_KEY = "dev-only-ephemeral-signing-key-change-in-production"

DEFAULT_LIGHT_TOKENS: dict[str, str] = {
    "paper": "#FAF7F0",
    "paper_deep": "#F2EDE1",
    "paper_ink": "#E8E1D0",
    "ink": "#14110C",
    "ink_90": "#2A2620",
    "ink_80": "#3D3830",
    "ink_60": "#6B645A",
    "ink_40": "#6E675C",
    "ink_20": "#C9C2B4",
    "ink_10": "#DCD6C8",
    "border_control": "#857D72",
    "accent": "#B8362A",
    "accent_ink": "#8C271E",
    "accent_wash": "#F3DFD9",
    "forest": "#3F5E3A",
    "forest_wash": "#E3E9DE",
    "ochre": "#9A6D1C",
    "ochre_wash": "#F0E5CC",
    "deepblue": "#2B4A6B",
    "deepblue_wash": "#DDE4EC",
}

DEFAULT_DARK_TOKENS: dict[str, str] = {
    "paper": "#161412",
    "paper_deep": "#201D19",
    "paper_ink": "#2D2923",
    "ink": "#F5F1E8",
    "ink_90": "#E5DFD3",
    "ink_80": "#D3CBBF",
    "ink_60": "#B2A99B",
    "ink_40": "#9E9587",
    "ink_20": "#474139",
    "ink_10": "#332E28",
    "border_control": "#8A8175",
    "accent": "#E36B5E",
    "accent_ink": "#F08C81",
    "accent_wash": "#3B201D",
    "forest": "#7FB377",
    "forest_wash": "#1F2E1D",
    "ochre": "#E0B256",
    "ochre_wash": "#332917",
    "deepblue": "#7FA6CC",
    "deepblue_wash": "#1D2A38",
}

DEFAULT_BRAND_PROFILE: dict[str, Any] = {
    "version": 1,
    "company_name": "Data Platform",
    "logo_url": "/logo-mark.svg",
    "logo_alt_en": "Company logo",
    "logo_alt_fr": "Logo de l'entreprise",
    "default_theme_mode": "system",
    "light_tokens": DEFAULT_LIGHT_TOKENS,
    "dark_tokens": DEFAULT_DARK_TOKENS,
    "published_by": "system",
    "published_at": "2026-12-01T00:00:00Z",
}


def get_environment() -> str:
    """Return normalized runtime environment name (default ``development``)."""
    return (os.environ.get("ENVIRONMENT") or "development").strip().lower()


def is_mock_auth_enabled() -> bool:
    """Return True ONLY when running in ``development`` and ``ENABLE_MOCK_AUTH=true``."""
    return (
        get_environment() == "development"
        and os.environ.get("ENABLE_MOCK_AUTH", "false").strip().lower() == "true"
    )


def platform_auth_enabled() -> bool:
    return not is_mock_auth_enabled() and os.environ.get("PLATFORM_AUTH_ENABLED", "").lower() == "true"


def get_tenant_id() -> str:
    """Return Entra tenant ID for Admin Console."""
    return (
        os.environ.get("ADMIN_CONSOLE_TENANT_ID")
        or os.environ.get("TENANT_ID")
        or ""
    ).strip()


def get_client_id() -> str:
    """Return dedicated Entra OIDC client ID for Admin Console."""
    return (
        os.environ.get("ADMIN_CONSOLE_CLIENT_ID")
        or os.environ.get("CLIENT_ID")
        or ""
    ).strip()


def get_client_secret() -> str:
    """Return Entra confidential client secret (if configured)."""
    return (
        os.environ.get("ADMIN_CONSOLE_CLIENT_SECRET")
        or os.environ.get("CLIENT_SECRET")
        or ""
    ).strip()


def get_api_audience() -> str:
    """Return dedicated Entra API audience for Admin Console."""
    return (
        os.environ.get("ADMIN_CONSOLE_API_AUDIENCE")
        or os.environ.get("API_AUDIENCE")
        or get_client_id()
    ).strip()


def get_redirect_uri() -> str:
    """Return OIDC callback URI."""
    return (
        os.environ.get("ADMIN_CONSOLE_REDIRECT_URI")
        or "http://localhost:8010/api/v1/auth/callback"
    ).strip()


def get_state_signing_key() -> bytes:
    """Return HMAC key for signing OIDC state cookies.

    In non-dev or non-mock mode, requires an explicit non-default ``STATE_SIGNING_KEY``.
    """
    raw = (os.environ.get("STATE_SIGNING_KEY") or "").strip()
    if raw and (is_mock_auth_enabled() or raw != _DEV_DEFAULT_KEY):
        return raw.encode("utf-8")
    if is_mock_auth_enabled():
        return _EPHEMERAL_DEV_KEY
    raise RuntimeError(
        "STATE_SIGNING_KEY must be set to a strong secret outside development mock mode."
    )


def get_allowed_origins() -> list[str]:
    """Return explicit CORS origins. Never falls back to ``*`` outside development."""
    raw = (os.environ.get("ALLOWED_ORIGINS") or "").strip()
    if not raw:
        if get_environment() == "development":
            return ["http://localhost:8010", "http://127.0.0.1:8010"]
        return []
    origins = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    if get_environment() != "development" and "*" in origins:
        raise RuntimeError("Wildcard '*' in ALLOWED_ORIGINS is forbidden outside development.")
    return origins


def get_downstream_status_timeout() -> float:
    """Return per-service timeout (seconds) for status fan-out."""
    try:
        return max(0.2, float(os.environ.get("DOWNSTREAM_STATUS_TIMEOUT_SECONDS", "3.0")))
    except ValueError:
        return 3.0


def get_downstream_action_timeout() -> float:
    """Return timeout (seconds) for mutating downstream action calls."""
    try:
        return max(0.5, float(os.environ.get("DOWNSTREAM_ACTION_TIMEOUT_SECONDS", "10.0")))
    except ValueError:
        return 10.0


def get_state_db_path() -> str:
    """Return SQLite database path for sessions, health snapshots, idempotency, and audit."""
    return (os.environ.get("STATE_DB_PATH") or str(BASE_DIR / "data" / "admin_console.sqlite")).strip()


def get_session_ttl_seconds() -> int:
    """Return server-side session lifetime in seconds."""
    try:
        return max(300, int(os.environ.get("SESSION_TTL_SECONDS", "3600")))
    except ValueError:
        return 3600


def _csv_env_set(name: str, default: str = "") -> set[str]:
    raw = os.environ.get(name, default)
    return {item.strip() for item in raw.split(",") if item.strip()}


def get_admin_groups() -> set[str]:
    """Return Entra group IDs mapped to full ``admin`` superset role."""
    return _csv_env_set("ADMIN_GROUPS", "admin_group")


def get_role_group_map() -> dict[str, set[str]]:
    """Return mapping of console role -> Entra group IDs."""
    return {
        "operations_viewer": _csv_env_set("ROLE_GROUPS_OPERATIONS_VIEWER", "ops_viewer_group"),
        "service_operator": _csv_env_set("ROLE_GROUPS_SERVICE_OPERATOR", "service_operator_group"),
        "brand_administrator": _csv_env_set("ROLE_GROUPS_BRAND_ADMINISTRATOR", "brand_admin_group"),
        "access_approver": _csv_env_set("ROLE_GROUPS_ACCESS_APPROVER", "access_approver_group"),
        "admin": get_admin_groups(),
    }


def _validate_service_url(url: str, label: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid URL for {label}: must be http(s) with host")
    return url.rstrip("/")


@dataclass(frozen=True)
class EnvironmentConfig:
    """Service endpoints, diagnostics URLs, and allowed role scope for one target environment."""

    name: str
    label_en: str
    label_fr: str
    portal_url: str
    dictionary_api_url: str
    table_data_api_url: str
    diagnostics_links: dict[str, str] = field(default_factory=dict)
    allowed_roles: tuple[str, ...] = VALID_ROLES
    delegated_scopes: dict[str, str] = field(default_factory=dict)
    role_groups: dict[str, frozenset[str]] = field(default_factory=dict)

    def roles_allowed_for(self, groups: list[str]) -> tuple[str, ...]:
        if not platform_auth_enabled():
            return self.allowed_roles
        return tuple(
            role for role in self.allowed_roles
            if not self.role_groups.get(role, frozenset()).isdisjoint(groups)
        )

    def service_url(self, service: str) -> str:
        """Return base URL for ``portal``, ``dictionary_api``, or ``table_data_api``."""
        mapping = {
            "portal": self.portal_url,
            "dictionary_api": self.dictionary_api_url,
            "table_data_api": self.table_data_api_url,
        }
        if service not in mapping:
            raise ValueError(f"Unknown service: {service}")
        return mapping[service]


_DEFAULT_ENVIRONMENTS: dict[str, dict[str, Any]] = {
    "development": {
        "label_en": "Development",
        "label_fr": "Développement",
        "portal_url": "http://localhost:8000",
        "dictionary_api_url": "http://localhost:8080",
        "table_data_api_url": "http://localhost:8090",
        "diagnostics_links": {
            "portal": "http://localhost:8000/health/ready",
            "dictionary_api": "http://localhost:8080/health/ready",
            "table_data_api": "http://localhost:8090/health/ready",
            "table_api_docs": "http://localhost:8090/docs",
        },
        "allowed_roles": list(VALID_ROLES),
    }
}


def load_environments_registry() -> dict[str, EnvironmentConfig]:
    """Load and validate the per-environment service registry from ``ENVIRONMENTS_CONFIG``."""
    cfg_path_raw = (os.environ.get("ENVIRONMENTS_CONFIG") or "").strip()
    if cfg_path_raw:
        cfg_path = Path(cfg_path_raw)
        if not cfg_path.is_absolute():
            cfg_path = BASE_DIR / cfg_path
        if not cfg_path.exists():
            raise FileNotFoundError(f"ENVIRONMENTS_CONFIG file not found: {cfg_path}")
        raw_data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    else:
        default_file = BASE_DIR / "environments.example.yaml"
        if default_file.exists():
            raw_data = yaml.safe_load(default_file.read_text(encoding="utf-8")) or {}
        else:
            raw_data = {"environments": _DEFAULT_ENVIRONMENTS}

    envs_dict = raw_data.get("environments")
    if not isinstance(envs_dict, dict) or not envs_dict:
        raise ValueError("Environment registry must contain a non-empty 'environments' mapping.")

    registry: dict[str, EnvironmentConfig] = {}
    for env_name, item in envs_dict.items():
        if not isinstance(item, dict):
            raise ValueError(f"Environment '{env_name}' must be a mapping.")
        norm_name = str(env_name).strip().lower()
        roles = tuple(item.get("allowed_roles") or VALID_ROLES)
        invalid_roles = [r for r in roles if r not in VALID_ROLES]
        if invalid_roles:
            raise ValueError(f"Invalid roles in environment '{norm_name}': {invalid_roles}")

        diag_raw = item.get("diagnostics_links") or {}
        diag_links: dict[str, str] = {}
        for k, v in diag_raw.items():
            if v:
                diag_links[str(k)] = _validate_service_url(str(v), f"{norm_name}.diagnostics_links.{k}")
        role_groups = item.get("role_groups") or {}
        delegated_scopes = item.get("delegated_scopes") or {}
        if not isinstance(role_groups, dict) or any(
            role not in VALID_ROLES or not isinstance(groups, list)
            or not all(isinstance(group, str) and group.strip() for group in groups)
            for role, groups in role_groups.items()
        ):
            raise ValueError(f"Invalid environment role groups for '{norm_name}'.")
        if not isinstance(delegated_scopes, dict) or any(
            service not in {"portal", "dictionary_api", "table_data_api"}
            or not isinstance(scope, str) or not scope.strip() or any(ch.isspace() for ch in scope)
            for service, scope in delegated_scopes.items()
        ):
            raise ValueError(f"Invalid delegated scopes for '{norm_name}'.")

        registry[norm_name] = EnvironmentConfig(
            name=norm_name,
            label_en=str(item.get("label_en") or norm_name.title()),
            label_fr=str(item.get("label_fr") or norm_name.title()),
            portal_url=_validate_service_url(str(item["portal_url"]), f"{norm_name}.portal_url"),
            dictionary_api_url=_validate_service_url(
                str(item["dictionary_api_url"]), f"{norm_name}.dictionary_api_url"
            ),
            table_data_api_url=_validate_service_url(
                str(item["table_data_api_url"]), f"{norm_name}.table_data_api_url"
            ),
            diagnostics_links=diag_links,
            allowed_roles=roles,
            role_groups={role: frozenset(groups) for role, groups in role_groups.items()},
            delegated_scopes=delegated_scopes,
        )
    return registry


def get_environment_config(env_name: str) -> EnvironmentConfig | None:
    """Look up a single environment by name (case-insensitive)."""
    registry = load_environments_registry()
    return registry.get((env_name or "").strip().lower())


def validate_startup_config() -> None:
    """Enforce fail-closed startup configuration outside development mock mode."""
    get_allowed_origins()
    load_environments_registry()
    if is_mock_auth_enabled():
        return
    missing = []
    if not get_tenant_id():
        missing.append("ADMIN_CONSOLE_TENANT_ID")
    if not get_client_id():
        missing.append("ADMIN_CONSOLE_CLIENT_ID")
    if not get_api_audience():
        missing.append("ADMIN_CONSOLE_API_AUDIENCE")
    if missing:
        raise RuntimeError(
            "Missing required production Entra OIDC settings: " + ", ".join(missing)
        )
    # Validates STATE_SIGNING_KEY is present and non-default.
    if not platform_auth_enabled():
        get_state_signing_key()
