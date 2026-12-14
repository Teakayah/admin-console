# Admin Console Operator Runbook

## 1. Investigating Degraded or Unavailable Panels

1. Select the affected environment (`development`, `staging`, `production`) in the top environment selector bar.
2. Inspect the service card on the **Overview** tab:
   - **Degraded**: The service responded with partial health issues; check `Last failure` and click **Open diagnostics** (`/health/ready`).
   - **Unavailable**: The service timed out or returned HTTP 5xx. The Console displays `Stale — last updated <timestamp>` from the last known healthy snapshot in Redis while keeping healthy service panels operational.
3. Open **Unified Audit Trail** and filter by `Service` or `Correlation ID` to trace recent operations.

## 2. Write-Behind Outbox & DLQ Recovery

- Audit and preference mutations write to the Console's Redis overlay and `ac:stream:pending_sync` before warehouse sync. The Operations panel shows dead letters for the authorized target environment and retries the current write revision.
- In **Operations → Write-Behind Outbox — Dead-Letter Queue (DLQ)**, operators with `operations_viewer` can inspect failed items in `stream:pending_sync:dlq`, and `service_operator` / `admin` can click **Retry DLQ Entry** (with confirmation dialog and `Idempotency-Key`) to re-queue the entry onto `stream:pending_sync`.

## 3. Safe Retry & Idempotency

- All mutating operations in **Operations**, **Branding Studio**, and **Access & API Governance** require confirmation and support an `Idempotency-Key` header backed by Redis (`IdempotencyGuard`).
- When retrying a timed-out sync or approval, supply the same `Idempotency-Key` so repeated calls return the cached outcome instead of triggering duplicate downstream jobs.
- Copy the returned `Correlation ID` from the confirmation banner to look up correlated events across the Console and downstream services in **Unified Audit Trail**.

## 4. Target Environment Mismatch (`409 Conflict`)

- Every mutating request includes `X-Target-Environment`. If a request targets a mismatched environment or an environment where your role is restricted, the Console or downstream service rejects it with `409 Conflict` or `403 Forbidden` without side effects.

## 5. Branding Rollback

1. Open **Branding Studio** as `brand_administrator` or `admin`.
2. Verify WCAG 2.1 AA contrast ratios shown live in the editor and via **Preview & Check WCAG Contrast**.
3. Locate a prior known-good version in **Published profile versions** and click **Restore**, or click **Reset to Editorial Defaults** to revert immediately.

## 6. Publishing & Testing Data APIs (`02 Data APIs`)

1. Open **02 Data APIs → Published APIs** as `access_approver` or `admin`, then open the **Publish Table API Wizard**.
2. In Step 1, search the catalog table, review inherited Entra ID `SELECT` principals (`BROWSE`-only grants are excluded), and select approved columns (checked columns propagate into Step 2 primary-key and sortable pickers).
3. In Step 2 & Step 3, choose `query_mode` (`flexible` vs `curated_presets_only`), optional `require_dq_pass`, daily cache tier, and bound Managed Workloads, then submit with confirmation.
4. Use **Preflight** and the interactive `LIMIT 5` **Try Query** sandbox (backed by `POST /api/v1/console/table-api/datasets/{dataset_id}/try-query` → `POST /api/v1/admin/datasets/{dataset_id}/try-query`) to inspect live sample rows, UC column masks, row filters, `X-Cache`, and `ETag`; every sample run is recorded under `table_api.dataset_try_query` in **Unified Audit Trail**.

## 7. Daily Cache Refresh, DQ-Held Epochs & Drift Remediation

- **DQ-Held Refreshes (`held_dq_failed`)**: Datasets with `require_dq_pass=True` reject daily epoch swaps and retain yesterday's verified `active_epoch` whenever catalog DQ status is missing (`UNKNOWN`) or non-`PASS`. Fix upstream data quality in Databricks/Dictionary, then trigger **Refresh & Warm All** in **02 Data APIs → Cache & Monitoring**.
- **Warmup Overdue (`warmup_overdue`)**: Triggered when no daily refresh completed within 26 hours; inspect scheduler webhooks or enqueue a manual refresh.
- **Schema & Permission Drift (`schema_drift_detected`)**: Run **Sync Permissions Now** in **Cache Optimization Advisor** to pull updated `SELECT` principals (with `O(1)` epoch invalidation) or edit `allowed_columns`/`warmup_queries` to drop removed source columns.

## 8. December 2026 Security Hardening Summary

- **Downstream Bearer Token & HTTPS Guard (`src/platform_auth.py`)**: `downstream_bearer()` validates HTTPS redirect/target scheme rules before checking mock/dev auth and fails closed with HTTP `503` if Entra browser auth is unavailable outside `development`.
- **Token Type Confusion & Thread-Safe Validation (`src/auth.py`)**: `validate_jwt_token()` rejects OIDC `id_token`s (tokens carrying `nonce` or matching `CLIENT_ID` without delegated `Console.Access` scope or explicit app roles when an API audience is configured), and `_decode_with_validator()` avoids mutating shared cached validator `_http_client` instances across concurrent requests.
- **Deployment & Secret Least-Privilege (`charts/admin-console/values.schema.json`, `.github/workflows/cd.yml`, `Dockerfile`)**: Redis TLS is enforced in both `staging` and `production` schemas, CD workflows pass explicit secrets without `id-token: write`, and application code under `/app` stays owned by `root:root` in the container image.
- **Operational Follow-Ups**: Pin third-party GitHub Actions to 40-character commit SHAs and run live `pip-audit --strict` against PyPI in connected CI. See [`tests/test_security_remediations.py`](../tests/test_security_remediations.py).
