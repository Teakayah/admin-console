# Security Posture — Internal Admin Console

## Authentication & Session Isolation

- **Dedicated Entra OIDC Client & PyJWT Validation**: Configured separately from end-user apps via `ADMIN_CONSOLE_CLIENT_ID`, `ADMIN_CONSOLE_API_AUDIENCE`, `ADMIN_CONSOLE_TENANT_ID`, and `ADMIN_CONSOLE_REDIRECT_URI` (or `PLATFORM_AUTH_ENABLED=true` with `platform_core.browser_auth.BrowserAuth`). Bearer JWTs are verified via `platform_core.auth.EntraJWTValidator` (`PyJWT[crypto]` RS256, `iss`, `aud`, `tid`, `exp`).
- **Fail-Closed Production Startup**: Outside `ENVIRONMENT=development` + `ENABLE_MOCK_AUTH=true`, startup fails if Entra settings, Redis connectivity (`REDIS_URL` with TLS/AUTH), or non-default `STATE_SIGNING_KEY` are missing, or if `ALLOWED_ORIGINS` contains `*`.
- **Per-Session Redis Isolation**: Browser sessions store isolated per-session MSAL `SerializableTokenCache` and session metadata in Redis with bounded TTL (`HttpOnly`, `SameSite=Lax`, `Secure` in production, `__Host-` prefix when `BrowserAuth` uses HTTPS).
- **CSRF Protection**: Cookie-authenticated mutating requests (`POST`, `PUT`, `PATCH`, `DELETE`) require an `X-CSRF-Token` header verified via constant-time comparison (`hmac.compare_digest`).
- **Mock Auth Gating**: Dev mock personas (`mock-ops-viewer`, `mock-service-operator`, `mock-brand-admin`, `mock-access-approver`, `mock-admin`) are active ONLY when `ENVIRONMENT=development` and `ENABLE_MOCK_AUTH=true`.

## Authorization & Environment Isolation

- **Least-Privilege 4-Role Matrix**: `operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, plus `admin` superset. Every endpoint validates the exact required role AND checks that the role is permitted in the target environment's `allowed_roles` / `roles_allowed_for(groups)`.
- **Environment Mismatch Guard (`409 Conflict`)**: `X-Target-Environment` is validated against the requested environment before dispatch and forwarded to downstream services so cross-environment mistakes fail closed with `409 Conflict`.

## HTTP Hardening, Airgap & Data Minimization

- `platform_core.middleware.SecurityHeadersMiddleware` (extended with `Referrer-Policy` and `Permissions-Policy`) injects `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Content-Security-Policy`, `Cache-Control: no-store`, and `Strict-Transport-Security` in production.
- `AIRGAPPED_MODE=true` disables external Google Fonts fetches and serves the local font stack from `platform_ui`.
- Audit logging (`AdminAuditStore`) and error messages sanitize/redact `token`, `secret`, `password`, `authorization`, `cookie`, `credential`, and table row fields so secrets and row values are never logged or persisted.
