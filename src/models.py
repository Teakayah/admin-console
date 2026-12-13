"""Pydantic schemas for the Internal Admin Console BFF."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

ConsoleRole = Literal[
    "operations_viewer",
    "service_operator",
    "brand_administrator",
    "access_approver",
    "admin",
]

ThemeMode = Literal["system", "light", "dark"]
ServiceStatusValue = Literal["healthy", "degraded", "unavailable"]


class UserProfile(BaseModel):
    """Authenticated Console operator profile returned by ``/api/v1/auth/me``."""

    oid: str
    email: str
    name: str
    roles: list[ConsoleRole]
    primary_role: ConsoleRole
    groups: list[str] = Field(default_factory=list)
    allowed_environments: list[str] = Field(default_factory=list)
    csrf_token: Optional[str] = None
    auth_mode: str = "entra"


class MockPersona(BaseModel):
    """Development-only mock operator persona."""

    id: str
    token: str
    label_en: str
    label_fr: str
    name: str
    email: str
    roles: list[ConsoleRole]
    description_en: str
    description_fr: str


class MockLoginRequest(BaseModel):
    """Body for ``POST /api/v1/auth/mock-login``."""

    persona: str = Field(min_length=1, max_length=64)


class EnvironmentSummary(BaseModel):
    """Environment entry with caller's effective permissions."""

    name: str
    label_en: str
    label_fr: str
    allowed_roles: list[str]
    caller_roles: list[str]
    can_view: bool
    can_operate: bool
    can_admin_brand: bool
    can_approve_access: bool
    diagnostics_links: dict[str, str] = Field(default_factory=dict)


class ReadinessDiagnostic(BaseModel):
    """Allowlisted result of a service's readiness probe."""

    status: Literal["ready", "not_ready", "unavailable"] = "unavailable"
    http_status: int | None = None
    store_ok: bool | None = None


class ServiceStatusPanel(BaseModel):
    """Normalized health panel for one downstream service."""

    service: str
    environment: str
    status: ServiceStatusValue
    version: str = "unknown"
    git_sha: str = "unknown"
    checked_at: str
    last_successful_at: Optional[str] = None
    last_successful_sync_at: Optional[str] = None
    last_failure: Optional[str] = None
    stale: bool = False
    metrics: dict[str, Any] = Field(default_factory=dict)
    diagnostics_url: Optional[str] = None
    readiness: ReadinessDiagnostic = Field(default_factory=ReadinessDiagnostic)
    http_status: Optional[int] = None
    probe_latency_ms: int | None = None


class OverviewResponse(BaseModel):
    """Aggregated health overview across Portal, Dictionary API, and Table Data API."""

    environment: str
    overall_status: ServiceStatusValue
    checked_at: str
    correlation_id: str
    services: list[ServiceStatusPanel]


class AuditEvent(BaseModel):
    """Unified audit event conforming to the Cross-App Admin Audit Contract."""

    event_id: str
    correlation_id: str
    service: str
    environment: str
    actor_email: str
    actor_role: str
    action: str
    resource: str
    outcome: str
    created_at: str
    details: dict[str, Any] = Field(default_factory=dict)


class AuditQueryResponse(BaseModel):
    """Aggregated audit response with partial-outage warnings if any service failed."""

    environment: str
    correlation_id: str
    total: int
    events: list[AuditEvent]
    unavailable_services: list[str] = Field(default_factory=list)


class ActionDispatchResult(BaseModel):
    """Outcome wrapper returned by Console mutating action endpoints."""

    correlation_id: str
    environment: str
    service: str
    action: str
    outcome: str
    status_code: int
    idempotent_replay: bool = False
    downstream_result: Any = None


class BrandPreviewRequest(BaseModel):
    """Payload forwarded to Portal ``POST /api/v1/admin/brand/preview`` and ``publish``."""

    company_name: str = Field(min_length=1, max_length=120)
    logo_url: str = Field(default="/logo-mark.svg", max_length=512)
    logo_alt_en: str = Field(default="Company logo", min_length=1, max_length=200)
    logo_alt_fr: str = Field(default="Logo de l'entreprise", min_length=1, max_length=200)
    default_theme_mode: ThemeMode = "system"
    light_tokens: dict[str, str]
    dark_tokens: dict[str, str]


class AccessRequestDecision(BaseModel):
    """Payload for ``PUT /api/v1/console/access-requests/{request_id}``."""

    status: Literal["approved", "rejected", "denied"]
    grant_group: Optional[str] = Field(default=None, max_length=128)
    reason: Optional[str] = Field(default=None, max_length=500)


class DatasetPolicyPayload(BaseModel):
    """Payload for Table Data API dataset policy creation/update."""

    catalog: str = Field(min_length=1, max_length=128)
    schema_name: str = Field(min_length=1, max_length=128, alias="schema")
    table: str = Field(min_length=1, max_length=128)
    classification: Literal["public", "internal", "restricted", "confidential"] = "internal"
    allowed_columns: list[str] = Field(default_factory=list)
    max_page_size: int = Field(default=100, ge=1, le=5000)
    export_enabled: bool = False
    max_export_rows: int = Field(default=10000, ge=0, le=1000000)
    max_export_bytes: int = Field(default=10485760, ge=0, le=536870912)
    status: Literal["pending", "approved", "revoked"] = "approved"
    approval_status: Optional[Literal["pending", "approved", "revoked"]] = None
    description: str = ""
    steward_email: str = ""
    permission_mode: Literal["catalog_sync", "catalog_subset"] = "catalog_sync"
    allowed_entra_groups: list[str] = Field(default_factory=list)
    permissions_synced_at: Optional[str] = None
    cache_enabled: bool = True
    cache_ttl_seconds: int = Field(default=86400, ge=0, le=604800)
    cache_scope: Literal["caller_private", "group_shared"] = "caller_private"
    stale_while_revalidate_seconds: int = Field(default=0, ge=0, le=86400)
    cache_max_entry_bytes: int = Field(default=1048576, ge=1024, le=10485760)
    warmup_enabled: bool = False
    warmup_max_pages: int = Field(default=1, ge=1, le=20)
    warmup_queries: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    auto_warm_top_n: int = Field(default=0, ge=0, le=25)
    query_mode: Literal["flexible", "curated_presets_only"] = "flexible"
    curated_presets: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    forced_filters: list[dict[str, Any]] = Field(default_factory=list, max_length=10)
    primary_key_column: Optional[str] = Field(default=None, max_length=128)
    sortable_columns: list[str] = Field(default_factory=list)
    allow_sorting: bool = True
    allow_pk_lookup: bool = False
    allow_aggregates: bool = False
    require_dq_pass: bool = False
    deprecation_status: Literal["active", "deprecated"] = "active"
    sunset_at: Optional[str] = Field(default=None, max_length=64)

    model_config = {"populate_by_name": True}


class DatasetPolicyPatchPayload(BaseModel):
    """Partial update payload for ``PUT /api/v1/console/table-api/datasets/{dataset_id}``."""

    classification: Optional[Literal["public", "internal", "restricted", "confidential"]] = None
    allowed_columns: Optional[list[str]] = Field(default=None, min_length=1)
    max_page_size: Optional[int] = Field(default=None, ge=1, le=5000)
    export_enabled: Optional[bool] = None
    max_export_rows: Optional[int] = Field(default=None, ge=0, le=1000000)
    max_export_bytes: Optional[int] = Field(default=None, ge=0, le=536870912)
    approval_status: Optional[Literal["pending", "approved", "revoked"]] = None
    description: Optional[str] = None
    steward_email: Optional[str] = None
    permission_mode: Optional[Literal["catalog_sync", "catalog_subset"]] = None
    allowed_entra_groups: Optional[list[str]] = None
    permissions_synced_at: Optional[str] = None
    cache_enabled: Optional[bool] = None
    cache_ttl_seconds: Optional[int] = Field(default=None, ge=0, le=604800)
    cache_scope: Optional[Literal["caller_private", "group_shared"]] = None
    stale_while_revalidate_seconds: Optional[int] = Field(default=None, ge=0, le=86400)
    cache_max_entry_bytes: Optional[int] = Field(default=None, ge=1024, le=10485760)
    warmup_enabled: Optional[bool] = None
    warmup_max_pages: Optional[int] = Field(default=None, ge=1, le=20)
    warmup_queries: Optional[list[dict[str, Any]]] = Field(default=None, max_length=20)
    auto_warm_top_n: Optional[int] = Field(default=None, ge=0, le=25)
    query_mode: Optional[Literal["flexible", "curated_presets_only"]] = None
    curated_presets: Optional[list[dict[str, Any]]] = Field(default=None, max_length=20)
    forced_filters: Optional[list[dict[str, Any]]] = Field(default=None, max_length=10)
    primary_key_column: Optional[str] = Field(default=None, max_length=128)
    sortable_columns: Optional[list[str]] = None
    allow_sorting: Optional[bool] = None
    allow_pk_lookup: Optional[bool] = None
    allow_aggregates: Optional[bool] = None
    require_dq_pass: Optional[bool] = None
    deprecation_status: Optional[Literal["active", "deprecated"]] = None
    sunset_at: Optional[str] = Field(default=None, max_length=64)


class WorkloadPayload(BaseModel):
    """Payload for Table Data API managed workload registration."""

    workload_id: Optional[str] = Field(default=None, max_length=128)
    name: Optional[str] = Field(default=None, max_length=128)
    entra_app_id: str = Field(min_length=1, max_length=128)
    uc_principal: str = Field(min_length=1, max_length=128)
    allowed_datasets: list[str] = Field(default_factory=list)
    status: Literal["active", "revoked"] = "active"
    description: str = ""


class QuotaPayload(BaseModel):
    """Payload for Table Data API quota and concurrency configuration."""

    scope: str = Field(default="default", min_length=1, max_length=128)
    max_concurrent_queries_per_caller: Optional[int] = Field(default=None, ge=1, le=100)
    max_concurrent_exports_per_caller: Optional[int] = Field(default=None, ge=1, le=50)
    warehouse_max_concurrency: Optional[int] = Field(default=None, ge=1, le=500)
    default_query_timeout_seconds: Optional[int] = Field(default=None, ge=1, le=300)
    max_rows_per_query: Optional[int] = Field(default=None, ge=1, le=100000)
    max_bytes_per_query: Optional[int] = Field(default=None, ge=1024, le=1073741824)
    extra: dict[str, Any] = Field(default_factory=dict)


class CacheRefreshPayload(BaseModel):
    """Payload for ``POST /api/v1/console/table-api/cache/refresh``."""

    dataset_ids: Optional[list[str]] = Field(default=None, max_length=200)
    trigger: str = Field(default="manual", min_length=1, max_length=64)
    async_mode: bool = False
    dq_status_by_dataset: Optional[dict[str, str]] = None


class DatasetWarmPayload(BaseModel):
    """Payload for ``POST /api/v1/console/table-api/datasets/{dataset_id}/cache/warm``."""

    trigger: str = Field(default="manual", min_length=1, max_length=64)
    dq_status: Optional[str] = None


class DatasetTryQueryPayload(BaseModel):
    """Bounded LIMIT 5 sandbox query payload for ``POST /api/v1/console/table-api/datasets/{dataset_id}/try-query``."""

    columns: Optional[list[str]] = None
    filters: list[dict[str, Any]] = Field(default_factory=list, max_length=25)
    order_by: list[dict[str, Any]] = Field(default_factory=list, max_length=5)
    preset_name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    page_size: int = Field(default=5, ge=1, le=5)


class DatasetPreflightPayload(BaseModel):
    """Payload for ``POST /api/v1/console/table-api/datasets/{dataset_id}/preflight``."""

    dry_run: bool = True
    catalog_columns: Optional[list[str]] = None
    catalog_select_principals: Optional[list[str]] = None


class SyncPermissionsPayload(BaseModel):
    """Payload for ``POST /api/v1/console/table-api/datasets/sync-permissions``."""

    dataset_ids: Optional[list[str]] = Field(default=None, max_length=200)
    permissions_by_dataset: Optional[dict[str, list[str]]] = None
    dry_run: bool = False
