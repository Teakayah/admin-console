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
- **Auditable Action Dispatch & Write-Behind Persistence**: Mandatory `X-Correlation-ID` propagation, `X-Target-Environment` `409 Conflict` safety guard, Redis `Idempotency-Key` deduplication, and `console_audit_log` writes via `platform_core.outbox.WriteBehindStore` (`ac:stream:pending_sync`) merged with read-only DuckDB snapshots.
- **Bilingual EN/FR & Brand-Aware Streamlit UI**: Built on `platform_ui` (`LocaleCatalog`, `BrandProfileClient`, `inject_theme_css`, `render_header`, `render_footer`, `render_signin_view`, `render_confirmation_modal`, `render_status_card`) with `System` / `Light` / `Dark` theme switching persisted per user via `ThemePreferenceStore`.

## Quickstart

Keep the shared platform checkout beside this repository. Start the Console API, Streamlit UI, Redis, and audit worker with:

```text
docker compose up --build -d
```

Open the standalone UI at `http://localhost:8501`. In the full platform demo, open it at `http://localhost:8010`.

Open **API monitor** as an Operations Viewer or an equivalent role for the target environment. The page shows Table Data API health, request counts and p95 latency, export progress, snapshot freshness, and active alerts. Use **Recent request errors** to search by correlation ID and **Open Swagger** to explore the API. Refresh manually or enable a check every 30 seconds while the page is open. The recent health checks are kept in the browser session. The API evaluates alerts independently of the console.

Choose **Follow this page** in API Monitor for the selected environment, then choose **Enable Chrome notifications** and approve the browser prompt. Following turns on checks every 30 seconds while API Monitor is open. A new firing or recovery event opens its environment in API Monitor when clicked. Use **Unfollow this page** to stop delivery. Preferences are scoped to your account and environment. Chrome permissions are per site and browser profile.

For an internal deployment, open Admin Console over HTTPS using a certificate trusted by the workstation. The API and Console use the existing internal service connections and Redis. Chrome displays the notification on Windows without a hosted push service. Keep API Monitor open to receive desktop notifications. The feed retains events for up to 15 minutes.

Open **Branding Studio** as a Brand Administrator for the selected environment to manage the company name, logo, and light and dark palettes. Upload a PNG, JPEG, or WEBP up to 256 KB with English and French alt text, then publish the profile to activate it in Data Portal.

## Verification

Install the requirements alongside the sibling shared packages, then run pytest:

```bash
python -m pip install -c ../data-platform-common/constraints/platform-constraints.txt \
  -r requirements-dev.txt '../data-platform-common/packages/platform-core[databricks]' \
  ../data-platform-common/packages/platform-ui
python -m pytest tests/ --ignore=tests/test_cross_app_integration.py -q
```

Install Helm and `redis-server` to include chart rendering and the real-Redis worker test. Run `tests/test_cross_app_integration.py` in a joint test environment with the three sibling apps and their Python runtime dependencies. See the [deployment guide](DEPLOYMENT.md) for staging requirements and SQLite audit cutover.
