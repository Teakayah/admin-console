# Override NODE_IMAGE / PYTHON_IMAGE with pinned @sha256:... digests in CI/CD
ARG NODE_IMAGE=node:22-slim
ARG PYTHON_IMAGE=python:3.11-slim

# Stage 1: Generate EN/FR locale bundle and build offline React/TS SPA
FROM ${NODE_IMAGE} AS frontend-builder
WORKDIR /app
COPY locale ./locale
COPY frontend ./frontend
COPY scripts ./scripts
RUN node scripts/build_frontend.mjs && node --check frontend/dist/assets/app.js

# Stage 2: Non-root Python runtime
FROM ${PYTHON_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENVIRONMENT=production \
    ENABLE_MOCK_AUTH=false \
    PORT=8010 \
    STATE_DB_PATH=/data/admin_console.sqlite

WORKDIR /app

RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g 10001 -m -s /bin/false appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY locale ./locale
COPY environments.example.yaml ./environments.example.yaml
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

RUN mkdir -p /data /tmp && chown -R 10001:10001 /app /data /tmp

USER 10001:10001
EXPOSE 8010

CMD ["sh", "-c", "exec uvicorn src.main:app --host 0.0.0.0 --port \"${PORT:-8010}\" --workers 1"]

# Build with --target platform-auth --build-context platform_common=../data-platform-common.
FROM runtime AS platform-auth
USER root
COPY --from=platform_common /packages/platform-core /tmp/platform-core
RUN pip install --no-cache-dir /tmp/platform-core && rm -rf /tmp/platform-core
USER 10001:10001

FROM runtime AS default
