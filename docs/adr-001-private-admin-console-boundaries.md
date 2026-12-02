# ADR-001: Private Admin Console Boundaries & Scoped Control Plane

- **Status**: Accepted (Updated for Common Platform Standardization)
- **Date**: 2026-12-01

## Context

Operational, branding, and access governance tasks span three distinct services: **Data Portal**, **Data Dictionary API**, and **Table Data API**. Embedding cross-service orchestration directly inside the end-user Data Portal increases blast radius, couples end-user sessions with privileged operations, and mixes public/employee access paths with infrastructure controls.

## Decision

1. **Separate Private Control Plane**: Deploy Internal Admin Console as a standalone Streamlit UI (`platform-ui`) + FastAPI BFF wrapped around the shared `platform-app` Helm library chart behind an internal-only sticky-session Ingress and private-CIDR `NetworkPolicy`.
2. **Dedicated Entra OIDC Client & PyJWT Validation**: Use a separate Entra OIDC client (`ADMIN_CONSOLE_CLIENT_ID` / `ADMIN_CONSOLE_API_AUDIENCE`) with `platform_core.auth.EntraJWTValidator` (`PyJWT[crypto]`) and per-session Redis MSAL isolation (`RedisMSALSessionManager` / `BrowserAuth`).
3. **4-Role Scoped RBAC**: Split privileged duties into `operations_viewer`, `service_operator`, `brand_administrator`, and `access_approver` (with `admin` as break-glass superset) so a brand administrator cannot trigger pipeline syncs or approve table data access, and a viewer cannot mutate any state.
4. **Redis Write-Behind & Ephemeral Cache**: Eliminate local SQLite; store ephemeral sessions, health snapshots, and idempotency records in Redis and write durable `console_audit_log` + `ui_theme_preferences` through `WriteBehindStore` (`stream:pending_sync`) merged with read-only DuckDB snapshots.
5. **Defense-in-Depth Environment Guards**: Validate role and target environment scope in the Console before dispatch AND forward `X-Target-Environment` + `X-Correlation-ID` + `Idempotency-Key` to downstream services, which independently enforce `409 Conflict` on environment mismatch.
6. **Partial-Outage Isolation**: Poll downstream `/api/v1/admin/status` and `/api/v1/admin/audit` concurrently with short timeouts and Redis-persisted `last_successful_at` snapshots so one unreachable service degrades only its own panel.

## Consequences

- Operators gain a single bilingual (EN/FR), brand-aware Streamlit cockpit across all three environments without Node.js build pipelines or local SQLite state.
- Every service implements the Shared Scoped Admin Contract (`/api/v1/admin/status`, `/api/v1/admin/audit`, `X-Target-Environment`, `X-Correlation-ID`, `Idempotency-Key`).
