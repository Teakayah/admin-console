# Internal Admin Console

Private control-plane BFF and bilingual (EN/FR) React/TypeScript SPA for operating, branding, and governing the Data Platform across **Data Portal**, **Data Dictionary API**, and **Table Data API**.

## Capabilities

- **Environment-scoped Overview & Outage Resilience**: Concurrent status polling across all three downstream services with strict short timeouts, stale-timestamp preservation, and direct diagnostics links.
- **Scoped 4-Role RBAC**:
  - `operations_viewer`: read-only health, freshness, and unified audit logs
  - `service_operator`: Power BI sync, Data Dictionary sync/retry, groups cache flush, and Table Data API export cancellation
  - `brand_administrator`: versioned company brand preview, WCAG contrast verification, publish, restore, and reset via Data Portal
  - `access_approver`: Portal access request approvals plus Table Data API dataset policies, managed workloads, and quotas
  - `admin`: superset of all roles
- **Auditable Action Dispatch**: Mandatory `X-Correlation-ID` propagation, `X-Target-Environment` `409 Conflict` safety guard, `Idempotency-Key` deduplication, and local dispatch audit recording.
- **Bilingual EN/FR & Brand-Aware Themes**: Single canonical `locale/en.json` + `locale/fr.json` compiled into `frontend/src/generated_messages.ts` by `scripts/build_frontend.mjs`, plus `System` / `Light` / `Dark` theme switching consuming active company tokens from Portal.

## Quickstart (Local Development)

```bash
# 1. Build frontend bundle (zero npm install required)
node scripts/build_frontend.mjs && node --check frontend/dist/assets/app.js

# 2. Run API + UI in development mock mode
ENVIRONMENT=development ENABLE_MOCK_AUTH=true \
  /Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m uvicorn src.main:app --port 8010

# 3. Run test suite
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
```

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md)
- [SECURITY.md](SECURITY.md)
- [DEPLOYMENT.md](DEPLOYMENT.md)
- [docs/admin-runbook.md](docs/admin-runbook.md)
- [docs/adr-001-private-admin-console-boundaries.md](docs/adr-001-private-admin-console-boundaries.md)
