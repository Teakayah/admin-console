# Internal Admin Console

Private control-plane FastAPI BFF and bilingual (EN/FR) Streamlit UI (`platform-ui`) for operating, branding, and governing the Data Platform across **Data Portal**, **Data Dictionary API**, and **Table Data API**.

## Capabilities

- **Environment-scoped Overview & Outage Resilience**: Concurrent status polling across all three downstream services with strict short timeouts, stale-timestamp preservation, and direct diagnostics links.
- **Scoped 4-Role RBAC**:
  - `operations_viewer`: read-only health, freshness, and unified audit logs
  - `service_operator`: Power BI sync, Data Dictionary sync/retry, groups cache flush, Write-Behind DLQ inspection/retry, and Table Data API export cancellation
  - `brand_administrator`: versioned company brand preview, WCAG 2.1 AA contrast verification, publish, restore, and reset via Data Portal
  - `access_approver`: Portal access request approvals plus Table Data API dataset policies, managed workloads, and quotas
  - `admin`: superset of all roles
- **Auditable Action Dispatch & Write-Behind Persistence**: Mandatory `X-Correlation-ID` propagation, `X-Target-Environment` `409 Conflict` safety guard, Redis `Idempotency-Key` deduplication, and `console_audit_log` writes via `platform_core.outbox.WriteBehindStore` (`stream:pending_sync`) merged with read-only DuckDB snapshots.
- **Bilingual EN/FR & Brand-Aware Streamlit UI**: Built on `platform_ui` (`LocaleCatalog`, `BrandProfileClient`, `inject_theme_css`, `render_header`, `render_footer`, `render_signin_view`, `render_confirmation_modal`, `render_status_card`) with `System` / `Light` / `Dark` theme switching persisted per user via `ThemePreferenceStore`.

## Quickstart (Local Development)

```bash
# 1. Start the FastAPI BFF (port 8010)
ENVIRONMENT=development ENABLE_MOCK_AUTH=true \
  /Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m uvicorn src.main:app --port 8010

# 2. Start the Streamlit UI (port 8501)
ENVIRONMENT=development ENABLE_MOCK_AUTH=true \
  /Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m streamlit run app.py --server.port 8501

# 3. Run unit & Streamlit AppTest suite
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ --ignore=tests/test_cross_app_integration.py -q
```
