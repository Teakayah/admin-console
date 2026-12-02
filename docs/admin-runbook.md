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
