# Deployment Guide — Internal Admin Console

## Container Build

```bash
docker build -t admin-console:1.0.0 .
```

The multi-stage `Dockerfile`:
1. Runs `node scripts/build_frontend.mjs && node --check frontend/dist/assets/app.js` in `node:22-slim`.
2. Installs runtime Python dependencies only in `python:3.11-slim` and runs as non-root UID/GID `10001`.

## Kubernetes & Helm

Helm chart: `charts/admin-console/` (validated by `values.schema.json`).
Standalone manifests: `k8s/`.

Required Kubernetes secret `admin-console-secrets`:
- `ADMIN_CONSOLE_CLIENT_SECRET`
- `STATE_SIGNING_KEY`

Deploy via Helm:

```bash
helm upgrade --install admin-console ./charts/admin-console \
  --namespace platform-admin --create-namespace \
  --set entra.tenantId=<TENANT_ID> \
  --set entra.clientId=<CONSOLE_CLIENT_ID> \
  --set entra.apiAudience=<CONSOLE_API_AUDIENCE>
```

## Network & Ingress Requirements

- Must use a private internal ingress class (`internal-nginx` / internal LoadBalancer).
- `NetworkPolicy` restricts Ingress to the internal ingress controller namespace and RFC1918 private CIDRs (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) and restricts Egress to cluster DNS and internal service ports (`443`, `8000`, `8080`, `8090`).
