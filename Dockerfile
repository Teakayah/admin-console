# Override PYTHON_IMAGE with a pinned @sha256:... digest in CI/CD
ARG PYTHON_IMAGE=python:3.11-slim

FROM ${PYTHON_IMAGE} AS builder
WORKDIR /build
COPY requirements.txt .
COPY --from=platform_common /packages/platform-core ./platform-core
COPY --from=platform_common /packages/platform-ui ./platform-ui
COPY --from=platform_common /constraints/platform-constraints.txt ./platform-constraints.txt
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip && \
    /opt/venv/bin/pip install --no-cache-dir -c platform-constraints.txt -r requirements.txt ./platform-core ./platform-ui

FROM ${PYTHON_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    ENVIRONMENT=production \
    ENABLE_MOCK_AUTH=false \
    AIRGAPPED_MODE=true \
    PORT=8010 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    SNAPSHOT_DB_PATH=/var/data/snapshots/admin_console_ro.duckdb

WORKDIR /app

RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g 10001 -m -s /bin/false appuser

COPY --from=builder /opt/venv /opt/venv
COPY app.py ./app.py
COPY src ./src
COPY scripts/migrate_audit.py ./scripts/migrate_audit.py
COPY locale ./locale
COPY environments.example.yaml ./environments.example.yaml

RUN mkdir -p /var/data/snapshots /tmp && chown -R 10001:10001 /app /var/data /tmp

USER 10001:10001
EXPOSE 8010 8501

# Default command launches the FastAPI BFF; Streamlit UI overrides via Helm/Compose command.
CMD ["sh", "-c", "exec uvicorn src.main:app --host 0.0.0.0 --port \"${PORT:-8010}\" --workers 1"]

# Build with --target platform-auth --build-context platform_common=../data-platform-common.
FROM runtime AS platform-auth

FROM runtime AS default
