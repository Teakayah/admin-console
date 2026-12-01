# ADR-001: Private Admin Console Boundaries & Scoped Control Plane

- **Status**: Accepted
- **Date**: 2026-12-01

## Context

Operational, branding, and access governance tasks span three distinct services: **Data Portal**, **Data Dictionary API**, and **Table Data API**. Embedding cross-service orchestration directly inside the end-user Data Portal increases blast radius, couples end-user sessions with privileged operations, and mixes public/employee access paths with infrastructure controls.

## Decision

1. **Separate Private Control Plane**: Deploy Internal Admin Console as a standalone BFF + SPA behind an internal-only Ingress and strict private-CIDR `NetworkPolicy`.
2. **Dedicated Entra App Registration**: Use a separate Entra OIDC PKCE client (`ADMIN_CONSOLE_CLIENT_ID` / `ADMIN_CONSOLE_API_AUDIENCE`) isolated from Portal, Dictionary, and Table Data API clients.
3. **4-Role Scoped RBAC**: Split privileged duties into `operations_viewer`, `service_operator`, `brand_administrator`, and `access_approver` (with `admin` as break-glass superset) so a brand administrator cannot trigger pipeline syncs or approve table data access, and a viewer cannot mutate any state.
4. **Defense-in-Depth Environment Guards**: Validate role and target environment scope in the Console before dispatch AND forward `X-Target-Environment` + `X-Correlation-ID` + `Idempotency-Key` to downstream services, which independently enforce `409 Conflict` on environment mismatch.
5. **Partial-Outage Isolation**: Poll downstream `/api/v1/admin/status` and `/api/v1/admin/audit` concurrently with short timeouts and persisted `last_successful_at` snapshots so one unreachable service degrades only its own panel.

## Consequences

- Operators gain a single bilingual (EN/FR), brand-aware cockpit across all three environments without exposing administrative endpoints on public end-user ingress routes.
- Every service must implement the Shared Scoped Admin Contract (`/api/v1/admin/status`, `/api/v1/admin/audit`, `X-Target-Environment`, `X-Correlation-ID`, `Idempotency-Key`).
