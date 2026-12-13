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
- **Dedicated `02 Data APIs` Hub & `05 Access Requests` Separation**:
  - **Published APIs & 3-Step Publish Wizard** (`src/ui/data_apis.py`, `src/ui/data_apis_wizard.py`): Search Data Dictionary catalog tables, inspect inherited Entra ID `SELECT` principals (excluding `BROWSE`-only principals) and PII column hints, configure curation controls (`require_dq_pass`, `query_mode`, `primary_key_column`, `sortable_columns`, `allow_pk_lookup`, `allow_sorting`, `allow_aggregates`, `forced_filters`, `curated_presets`, `deprecation_status`, `sunset_at`), apply 1-click daily cache presets, bind Managed Workloads, run inline **Preflight** and interactive `LIMIT 5` **Try Query** sandbox verification, approve/revoke/edit/warm/purge dataset caches, and copy ready-to-use `curl` / Python / ETL webhook snippets.
  - **Consumers & Quotas**: Register, edit, suspend/reactivate, or delete Managed Workloads and configure global or per-workload `scope` quotas.
  - **Cache & Monitoring** (`src/ui/api_monitor.py`, `src/ui/cache_advisor.py`): Monitor live health, request/latency trends, Daily Refresh & Blue/Green Warmup status, Warehouse Offload & DBU/compute-seconds savings KPIs, active Export Jobs, and the **Cache Optimization Advisor** (low hit rates, oversized bypasses, high miss latency, unpinned hot queries with 1-click **Pin to Daily Warmup**, Entra ID permission drift with 1-click **Sync Permissions Now**, `warmup_overdue` / DQ-held indicators, and `schema_drift_detected` warnings). Deep links (`?view=api_monitor`, `?notification_view=api_monitor`) route directly into this sub-tab.
  - **Gateway & Onboarding**: Live Swagger UI link, Entra ID scopes/roles, and APIM contract summary.

In **Data APIs → Published APIs**, open the publish wizard and go to **Client onboarding** to save or resume a request. Select the dataset, example columns, approved Entra group or registered managed identity, and two distinct Entra object IDs for testing. An optional concurrency limit applies to the selected test identity across datasets. After approval and policy binding, copy the quickstart and run the sample through APIM with each identity. Paste both `X-Correlation-ID` response headers into the wizard to verify and save the results.
  - **`05 Access Requests`**: Dedicated workspace/dashboard Portal approval workflow separated cleanly from Table Data API governance.

## Quickstart

Keep the shared platform checkout beside this repository. Start the Console API, Streamlit UI, Redis, and audit worker with:

```text
docker compose up --build -d
```

Open the standalone UI at `http://localhost:8501`. In the full platform demo, open it at `http://localhost:8010`.

Open **02 Data APIs → Cache & Monitoring** (or **Overview → Open Data APIs**) as an `operations_viewer` or equivalent role for the target environment. The view surfaces Table Data API health, cache hit rate and warehouse queries avoided, export progress, warmup status, snapshot freshness, Cache Optimization Advisor recommendations, and active alerts (`cache_hit_rate_low`, `cache_backend_bypass`, `warmup_failed`, etc.). Use **Recent request errors** to search by correlation ID and **Gateway & Onboarding → Open Swagger** to explore the API. Refresh manually or enable a check every 30 seconds while the page is open. The recent health checks are kept in the browser session. The API evaluates alerts independently of the console.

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
