# Security Posture — Internal Admin Console

## Authentication & Session Isolation

- **Dedicated Entra OIDC PKCE Client**: Configured separately from end-user apps via `ADMIN_CONSOLE_CLIENT_ID`, `ADMIN_CONSOLE_API_AUDIENCE`, `ADMIN_CONSOLE_TENANT_ID`, and `ADMIN_CONSOLE_REDIRECT_URI`.
- **Fail-Closed Production Startup**: Outside `ENVIRONMENT=development` + `ENABLE_MOCK_AUTH=true`, startup fails if Entra settings or a non-default `STATE_SIGNING_KEY` are missing, or if `ALLOWED_ORIGINS` contains `*`.
- **Server-Side Session Store**: Browser sessions receive only an opaque cryptographic `ac_session` (`HttpOnly`, `SameSite=Lax`, `Secure` in production). Tokens never touch `localStorage` or `sessionStorage`.
- **CSRF Protection**: Cookie-authenticated mutating requests (`POST`, `PUT`, `PATCH`, `DELETE`) require an `X-CSRF-Token` header matching the session's CSRF token via constant-time comparison (`hmac.compare_digest`).
- **Mock Auth Gating**: Dev mock personas (`mock-ops-viewer`, `mock-service-operator`, `mock-brand-admin`, `mock-access-approver`, `mock-admin`) are active ONLY when `ENVIRONMENT=development` and `ENABLE_MOCK_AUTH=true`.

## Authorization & Environment Isolation

- **Least-Privilege 4-Role Matrix**: `operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, plus `admin` superset. Every endpoint validates the exact required role AND checks that the role is permitted in the target environment's `allowed_roles`.
- **Environment Mismatch Guard (`409 Conflict`)**: `X-Target-Environment` is validated against the requested environment before dispatch and forwarded to downstream services so cross-environment mistakes fail closed with `409 Conflict`.

## HTTP Hardening & Data Minimization

- `SecurityHeadersMiddleware` injects `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, strict `Content-Security-Policy` (`default-src 'self'`, `object-src 'none'`, `frame-ancestors 'none'`), `Permissions-Policy`, `Cache-Control: no-store`, and `Strict-Transport-Security` in production.
- Audit logging and error messages sanitize/redact `token`, `secret`, `password`, `authorization`, `cookie`, `credential`, and table row fields so secrets and row values are never logged or persisted.
