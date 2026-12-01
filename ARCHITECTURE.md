# Architecture — Internal Admin Console

## System Context

The Internal Admin Console acts as a private Backend-for-Frontend (BFF) and operator UI sitting strictly behind an internal Kubernetes Ingress and private-CIDR `NetworkPolicy`. It never connects directly to Databricks Unity Catalog or Power BI; instead, it orchestrates scoped administrative endpoints on the three domain services:

1. **Data Portal** (`portal_url`)
   - `GET /api/v1/admin/status`, `GET /api/v1/admin/audit`
   - `POST /api/v1/admin/pbi-sync`
   - `GET /api/v1/brand/active`, `GET/POST /api/v1/admin/brand/*`
   - `GET/PUT /api/v1/admin/access-requests`
2. **Data Dictionary API** (`dictionary_api_url`)
   - `GET /api/v1/admin/status`, `GET /api/v1/admin/audit`
   - `POST /api/v1/admin/sync/trigger`, `POST /api/v1/admin/sync/retry/{job_id}`, `POST /api/v1/admin/groups-cache/flush`
3. **Table Data API** (`table_data_api_url`)
   - `GET /api/v1/admin/status`, `GET /api/v1/admin/audit`
   - `GET /api/v1/admin/exports`, `POST /api/v1/admin/exports/{job_id}/cancel`
   - `GET/POST/PUT /api/v1/admin/datasets`, `GET/POST/PUT/DELETE /api/v1/admin/workloads`, `GET/PUT /api/v1/admin/quotas`
   - `GET /api/v1/developer/onboarding`

## Backend Modules

- `src/config.py`: Fail-closed startup validation, Entra OIDC settings, and YAML environment registry (`ENVIRONMENTS_CONFIG`).
- `src/store.py`: Thread-safe SQLite `StateStore` (`sessions`, `service_health_snapshots`, `console_audit_log`, `idempotency_records`) with sensitive-key redaction.
- `src/auth.py` & `src/routers/auth_router.py`: Separate Entra ID OIDC PKCE BFF client, JWKS rotation with `asyncio.Lock`, isolated server-side sessions (`ac_session` HttpOnly cookie), `X-CSRF-Token` validation, and 4-role + `admin` RBAC.
- `src/correlation.py`: `CorrelationIdMiddleware` accepting/generating `X-Correlation-ID` on every request and echoing it in every response.
- `src/services/aggregator.py`: Concurrent `asyncio.gather(..., return_exceptions=True)` overview polling with per-service timeout isolation and unified cross-service audit aggregation.
- `src/services/dispatcher.py`: Pre-dispatch role + environment scope validation, `X-Target-Environment` mismatch detection (`409`), `Idempotency-Key` deduplication, and downstream proxy dispatch.
- `src/http_client.py`: Pluggable `httpx.AsyncClient` / `ASGITransport` factory enabling deterministic multi-app integration tests.

## Frontend Architecture

- `scripts/build_frontend.mjs`: Compiles `locale/en.json` and `locale/fr.json` into `frontend/src/generated_messages.ts` (asserting 100% key parity), transpiles TSX, strips TypeScript types via Node's native `stripTypeScriptTypes`, and bundles an offline React 18-compatible runtime into `frontend/dist/assets/app.js`.
- `frontend/src/theme.ts`: Dynamically maps active Portal light/dark brand tokens onto CSS custom properties for `System`, `Light`, and `Dark` theme modes.
