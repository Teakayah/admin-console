# Architecture — Internal Admin Console

## System Context

The Internal Admin Console pairs a **Streamlit UI** (`app.py`, `src/ui/*`) built on `platform-ui` with a thin **FastAPI BFF** (`src/main.py`, `src/routers/*`) sitting strictly behind an internal Kubernetes Ingress (with Streamlit cookie affinity) and private-CIDR `NetworkPolicy`. It never connects directly to Databricks Unity Catalog or Power BI; instead, it orchestrates scoped administrative endpoints on the three domain services:

1. **Data Portal** (`portal_url`)
   - `GET /api/v1/admin/status`, `GET /api/v1/admin/audit`
   - `POST /api/v1/admin/pbi-sync`
   - `GET /api/v1/brand/active`, `GET/POST /api/v1/admin/brand/*`
   - `GET/PUT /api/v1/admin/access-requests`
2. **Data Dictionary API** (`dictionary_api_url`)
   - `GET /api/v1/admin/status`, `GET /api/v1/admin/audit`
   - `POST /api/v1/admin/sync/trigger`, `POST /api/v1/admin/sync/retry/{job_id}`, `POST /api/v1/admin/groups-cache/flush`
   - `GET /api/v1/admin/catalog/tables`, `GET /api/v1/admin/catalog/tables/{catalog}/{schema}/{table}/permissions`
3. **Table Data API** (`table_data_api_url`)
   - `GET /api/v1/admin/status`, `GET /api/v1/admin/audit`
   - `GET /api/v1/admin/exports`, `POST /api/v1/admin/exports/{job_id}/cancel`
   - `GET/POST/PUT /api/v1/admin/datasets`, `POST /api/v1/admin/datasets/{dataset_id}/preflight`, `POST /api/v1/admin/datasets/{dataset_id}/try-query` (proxied via Console `POST /api/v1/console/table-api/datasets/{dataset_id}/try-query` with `TableData.Admin`, capped at `LIMIT 5` and recorded in `console_audit_log` + downstream audit), `POST /api/v1/admin/datasets/sync-permissions`
   - `POST /api/v1/admin/cache/refresh`, `POST /api/v1/admin/datasets/{dataset_id}/cache/{warm,invalidate}`, `GET /api/v1/admin/datasets/{dataset_id}/cache/hot-queries`
   - `GET/POST/PUT/DELETE /api/v1/admin/workloads`, `GET/PUT /api/v1/admin/quotas`
   - `GET /api/v1/developer/onboarding`

## Backend & Storage Modules (`platform-core`)

- `src/config.py`: Fail-closed startup validation via `platform_core.config`, Entra OIDC settings, and YAML environment registry (`ENVIRONMENTS_CONFIG`).
- `src/store.py`: Zero-SQLite `StateStore` backed by `platform_core.redis_client`, `platform_core.outbox.WriteBehindStore`, `platform_core.db.ReadOnlyDuckDBManager`, `platform_core.admin.AdminAuditStore`, `platform_core.admin.IdempotencyGuard`, and `platform_core.sync_worker.PlatformSyncWorker`:
  - **Durable audit and preferences**. `console_audit_log` and `ui_theme_preferences` write to the Console's `ac:stream:pending_sync` and Redis overlay. A singleton worker uses a dedicated Databricks OAuth identity and publishes a generation-tagged read-only snapshot. The Redis-backed demo sink preserves state across worker restarts.
  - **Ephemeral State**: Sessions (`ac:session:*` + `RedisMSALSessionManager`), `service_health_snapshots` (`ac:health:*`), and `idempotency_records` (`ac:idemp:*`) live in Redis with bounded TTLs.
- `src/auth.py` & `src/platform_auth.py` & `src/routers/auth_router.py`: `EntraJWTValidator` (`PyJWT[crypto]` RS256 JWKS with lock-guarded `kid` rotation), `BrowserAuth` / `RedisMSALSessionManager`, isolated server-side sessions (`ac_session`), `X-CSRF-Token` validation, and 4-role + `admin` RBAC.
- `src/correlation.py` & `src/main.py`: `platform_core.middleware.CorrelationIDMiddleware` and `SecurityHeadersMiddleware` enforcing strict headers and `X-Correlation-ID` propagation.
- `src/services/aggregator.py`: Concurrent `asyncio.gather(..., return_exceptions=True)` overview polling with per-service timeout isolation and unified cross-service audit aggregation.
- `src/services/dispatcher.py`: Pre-dispatch role + environment scope validation, `X-Target-Environment` mismatch detection (`409`), `Idempotency-Key` deduplication, OBO/delegated token exchange, and downstream proxy dispatch.
- `src/http_client.py`: Pluggable `platform_core.http_client` factory supporting `ASGITransport` injection.

## Frontend Architecture (`platform-ui` + Streamlit)

- `app.py`, `src/routers/{actions,actions_branding,actions_governance,actions_table_api_ops,client_onboarding}.py`, & `src/ui/{client,overview,data_apis,data_apis_wizard,data_apis_sandbox,api_monitor,cache_advisor,operations,branding,governance,audit}.py`: Bilingual EN/FR Streamlit UI + scoped BFF actions using `platform_core.table_api_client`, `platform_ui` (`LocaleCatalog`, `BrandProfileClient`, `inject_theme_css`, `render_header`, `render_footer`, `render_signin_view`, `render_confirmation_modal`, `render_status_card`), and `ThemePreferenceStore`. `02 Data APIs` unifies Published APIs, 3-step Publish Wizard (with Step 1 -> Step 2 selected column propagation), Sandbox & Handoff Snippets, Consumers & Quotas, Cache & Monitoring (with Daily Warmup & Cache Optimization Advisor), and Gateway & Onboarding; `05 Access Requests` focuses solely on Data Portal access requests.
- `locale/en.json` & `locale/fr.json`: Canonical bilingual message catalogs verified for 100% key and placeholder parity via `platform_ui.i18n.assert_locale_parity`.
