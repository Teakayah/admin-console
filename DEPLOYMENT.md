# Deployment Guide — Internal Admin Console

## Container Build

```bash
docker build -t admin-console:2.0.0 .
```

The pure Python 3.11 multi-stage `Dockerfile`:
1. Installs locked Python 3.11 dependencies (`requirements.txt`, including `platform-core`, `platform-ui`, `streamlit`, `fastapi`, `redis`, `PyJWT[crypto]`, `msal`, `duckdb`) into `/opt/venv`.
2. Copies `app.py`, `src/`, `locale/`, and `environments.example.yaml` into a hardened `python:3.11-slim` runtime running as non-root UID/GID `10001` with `AIRGAPPED_MODE=true`.

## Kubernetes & Helm (`platform-app`)

Helm chart: `charts/admin-console/` wraps the shared `data-platform-common` `platform-app` library chart and enforces `values.schema.json`:
- Private internal Ingress (`className: internal-nginx`) with Streamlit WebSocket & cookie affinity (`stickySession.enabled: true`, `cookieName: ADMIN_CONSOLE_AFFINITY`) and RFC1918 `privateCidrs`.
- `NetworkPolicy` restricting Ingress to the release namespace / ingress path and Egress to cluster DNS and internal ports (`443`, `6379`, `8000`, `8010`, `8080`, `8090`).
- Redis TLS (`redis.tls.enabled: true`), Redis AUTH (`redis.auth.existingSecret`), and AOF persistence (`redis.persistence.appendonly: true`).
- `syncWorker.replicas: 1` draining `stream:pending_sync` to the SQL Warehouse and rebuilding read-only DuckDB snapshots.
- Non-root read-only root filesystem, dropped capabilities (`ALL`), and no `envFrom`.

Required Kubernetes secrets:
- `admin-console-secrets`: `ADMIN_CONSOLE_CLIENT_SECRET`, `STATE_SIGNING_KEY`
- `redis-auth`: `password`

Deploy via Helm:

```bash
helm upgrade --install admin-console ./charts/admin-console \
  --namespace platform-admin --create-namespace \
  --set auth.tenantId=<TENANT_ID> \
  --set auth.clientId=<CONSOLE_CLIENT_ID> \
  --set auth.apiAudience=<CONSOLE_API_AUDIENCE>
```
