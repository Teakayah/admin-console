# Internal Admin Console deployment

## Local demo

Keep the `data-platform-common` checkout beside `admin-console`. On the Windows VM or another host with Docker Compose v2:

```text
docker compose up --build -d
docker compose ps
```

Open the Streamlit UI at `http://localhost:8501`. The internal API is available at `http://localhost:8010` on the same loopback interface. The local stack starts Redis with AOF, an API, a UI, and a singleton audit and theme sync worker. The standalone registry example lists development endpoints. To operate on the other apps in their containers, run the full platform Compose stack from the Dictionary checkout. The joint stack exposes the Console UI at `http://localhost:8010` and its API at `http://localhost:8011`.

To build the non-root image without starting it:

```text
docker buildx build --load --build-context platform_common=../data-platform-common -t admin-console:2.0.0 .
```

## Kubernetes prerequisites

- Configure a private ingress controller, a TLS certificate for the Console host, and allowed private network ranges. The chart routes the UI and its WebSocket under `/`, and routes the browser authentication endpoints under `/api/v1/auth` to the internal API Service. The Streamlit process uses the same-origin Entra session and talks to the API through that private Service.
- Register the Console's Entra confidential client and set its HTTPS redirect URI to `https://<console-host>/api/v1/auth/callback`. Set the tenant, client ID, expected audience and role groups. The staging and production chart enables shared MSAL auth. Enable the appropriate tenant Conditional Access and confirm the downstream delegated scopes before opening access.
- Put the environment registry in the `admin-console-environments` ConfigMap with key `environments.yaml`. Use HTTPS upstream origins and per-service delegated scopes with the [registry format](environments.example.yaml). Configure the API's `ADMIN_GROUPS` and `ROLE_GROUPS_*` environment variables with the Entra group IDs, and use the registry's role allowlists to limit actions by environment.
- Provision TLS Redis with AOF and durable storage. Create the `admin-console-redis` Secret with `url` and `password`. Use the `ac:` Redis state prefix and a dedicated instance or ACL scoped to the Console's state and auth keys.
- Create the `admin-console-secrets` Secret with key `ADMIN_CONSOLE_CLIENT_SECRET`. Create the `admin-console-warehouse-sync` Secret with keys `client-id` and `client-secret`. The Entra secret goes to the API, and the warehouse secret goes to the singleton worker.
- Provision a Databricks SQL warehouse and dedicated schema. Run [the table DDL](sql/create-sync-tables.sql) with that catalog and schema selected. For an existing deployment, rerun the additive DDL before restarting the sync worker to create `console_client_onboarding`. Grant the sync principal warehouse access, usage of the catalog and schema, and `SELECT` and `MODIFY` on the state tables.
- Set `diagnostics_links.table_api_gateway` to the client-facing HTTPS APIM base URL including the API path, for example `https://api.example.com/table-data`. Set `diagnostics_links.table_api_openapi` to the hosted consumer OpenAPI contract. The onboarding quickstart uses these links for the selected environment.
- Provide a ReadWriteMany storage class with atomic file replacement support. The API and UI mount the snapshots read-only. The API stays unready in staging or production until the first audit snapshot is published.

Example non-secret values:

```yaml
environment: staging
auth:
  tenantId: "<tenant-id>"
  clientId: "<console-app-client-id>"
  apiAudience: "<console-api-audience>"
ingress:
  host: "admin-console.staging.internal"
config:
  ADMIN_CONSOLE_REDIRECT_URI: "https://admin-console.staging.internal/api/v1/auth/callback"
  ADMIN_GROUPS: "<admin-group-ids>"
warehouseSync:
  host: "https://<workspace-host>"
  warehouseId: "<sql-warehouse-id>"
  catalog: "data_governance"
  schema: "admin_console"
persistence:
  storageClassName: "<RWX-storage-class>"
image:
  repository: "<published-image-repository>"
  digest: "sha256:<published-image-digest>"
```

```bash
helm dependency build charts/admin-console
helm lint --strict charts/admin-console -f staging-values.yaml
helm upgrade --install admin-console charts/admin-console \
  --namespace platform-admin --create-namespace -f staging-values.yaml --atomic --timeout 5m
```

All three workloads use the same image digest. For hosted releases, make the common repository available to the Console, set a read-only `PLATFORM_COMMON_TOKEN` for a private checkout, and pin the reusable workflow and shared-source checkout to the same commit. Set `ADMIN_CONSOLE_HELM_VALUES` to the values file relative to the chart.

## Cut over legacy audit history

1. Pause legacy Console writers and take a SQLite backup. Keep the old deployment and backup until cutover verification succeeds.
2. Run `python -m scripts.migrate_audit /path/to/backup.sqlite` to count the audit rows. Run again with `--apply` and the target Redis and snapshot configuration to enqueue them. The importer preserves event IDs and correlation IDs, sanitizes historical details, and rejects conflicting destination records.
3. Start one sync worker, verify the new warehouse rows and snapshot, then bring up the Console API and UI. Operators sign in again after cutover. Legacy session credentials, health cache, and idempotency reservations expire with the old deployment.
4. Check audit counts and selected correlation IDs before enabling mutations. If reverting after accepting new mutations, reconcile those writes before reopening the legacy system.

The Console worker drains only its own outbox. Inspect or retry dead letters through the Console's Operations panel for the current authorized environment. If an entry refers to an older write revision, the worker leaves it in the dead-letter stream for investigation.

## ETL / Daily Refresh Webhook Integration Guide

When upstream Databricks pipelines finish their daily table reload, invoke Table Data API's Blue/Green pre-warming webhook (`POST /api/v1/admin/cache/refresh`) so approved `group_shared` datasets warm in staging and flip atomically before consumers hit Redis.

### Required Authentication & Headers

- **Entra Token**: Obtain a token with `TableData.Admin` + `service_operator` / `access_approver` / `api_steward` / `admin` role for the target environment.
- **Headers**:
  - `Authorization: Bearer <token>`
  - `X-Target-Environment: <development|staging|production>` (required; mismatches return `409 Conflict`)
  - `Idempotency-Key: daily-<YYYY-MM-DD>` (prevents duplicate SQL Warehouse warmup runs on pipeline retries)

### Integration Snippets

**Databricks Workflows (Python notebook/job final task):**

```python
import datetime, httpx

resp = httpx.post(
    f"{TABLE_DATA_API_INTERNAL_URL}/api/v1/admin/cache/refresh",
    headers={
        "Authorization": f"Bearer {entra_admin_token}",
        "X-Target-Environment": TARGET_ENV,
        "Idempotency-Key": f"daily-{datetime.date.today().isoformat()}",
    },
    json={"trigger": "daily_etl", "async_mode": False},
    timeout=120.0,
)
resp.raise_for_status()
```

**Azure Data Factory (Web Activity):**

- **URL**: `@{pipeline().parameters.TableDataApiUrl}/api/v1/admin/cache/refresh`
- **Method**: `POST`
- **Headers**: `X-Target-Environment = @{pipeline().parameters.TargetEnv}`, `Idempotency-Key = @{concat('daily-', formatDateTime(utcnow(), 'yyyy-MM-dd'))}`
- **Body**: `{"trigger":"daily_etl","async_mode":true}` (returns `202 Accepted` with `job_id` for worker execution)

**Apache Airflow (`SimpleHttpOperator`):**

```python
SimpleHttpOperator(
    task_id="warm_table_data_cache",
    http_conn_id="table_data_api_internal",
    endpoint="/api/v1/admin/cache/refresh",
    method="POST",
    headers={
        "Authorization": "Bearer {{ ti.xcom_pull(task_ids='get_entra_token') }}",
        "X-Target-Environment": "{{ var.value.environment }}",
        "Idempotency-Key": "daily-{{ ds }}",
    },
    data='{"trigger": "daily_etl", "async_mode": false}',
)
```

### Troubleshooting Cache & Warmup Alerts

| Alert Code | Symptom & Likely Cause | Remediation |
|---|---|---|
| `cache_hit_rate_low` | Hit rate fell below threshold across recent traffic. High filter cardinality, unpinned hot queries, or `cache_scope=caller_private` on a non-RLS table. | Open **02 Data APIs → Cache & Monitoring → Cache Optimization Advisor** and click **Pin Hot Query to Daily Warmup**, or adjust `cache_ttl_seconds` / `cache_scope`. |
| `cache_backend_bypass` | Redis read/write errors forced queries straight to SQL Warehouse (`X-Cache: BYPASS`). | Check Redis TLS/AOF connectivity and pod memory limits; inspect `ContainerLogV2` in Azure Monitor using `table-data-api/docs/azure-monitor-alerts.kql`. |
| `warmup_failed` | Daily Blue/Green refresh failed on one or more approved datasets (warehouse timeout, missing UC grant on `admin_principals`, or disallowed column). | Run **Preflight** on affected datasets in **02 Data APIs → Published APIs**, fix blocking columns/grants, then trigger **Refresh & Warm All**. |
| `warmup_overdue` | Group-shared warmed dataset has not completed a daily refresh in >26h or was held (`held_dq_failed`) because catalog Data Quality status was not `PASS`. | Verify ETL scheduler webhook triggers `POST /api/v1/admin/cache/refresh`, resolve upstream DQ checks if held, and confirm `PERMISSION_SYNC_INTERVAL_SECONDS` worker heartbeats. |
| `schema_drift_detected` | Background worker detected approved/sortable/PK/warmup columns missing from the upstream Unity Catalog table schema. | Open **02 Data APIs → Cache & Monitoring → Cache Optimization Advisor** and update the dataset policy columns before re-warming. |
