"""Verification of the Admin Console's split web runtime and durable audit worker."""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from http.cookies import SimpleCookie
from pathlib import Path

import httpx
import pytest
import yaml
from platform_core.outbox import WriteBehindStore
from platform_core.redis_client import InMemoryRedisClient, LiveRedisClient, RedisError
from platform_core.preferences import ThemePreferenceStore

from scripts.migrate_audit import import_audit, read_audit_backup
from src.store import StateStore
from src.ui.client import ConsoleBackendClient, ConsoleThemePreferences
from src.worker import build_worker

ROOT = Path(__file__).resolve().parents[1]


def test_streamlit_backend_forwards_the_session_and_csrf_only_to_console(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    session_cookie = "__Host-admin-console-session"
    requests = []

    def backend(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        cookies = SimpleCookie(request.headers.get("cookie"))
        assert set(cookies) == {session_cookie, "ac_csrf_token"}
        assert request.url.host == "admin-console-api"
        if request.method == "POST":
            assert request.headers["X-CSRF-Token"] == "test-csrf"
        return httpx.Response(200, json={"user": {"oid": "operator"}})

    with closing(ConsoleBackendClient(
        "https://admin-console-api:8010",
        browser_cookies={
            session_cookie: "test-session", "ac_csrf_token": "test-csrf",
            "dd_portal_session": "unrelated", "other_session": "unrelated",
        },
        transport=httpx.MockTransport(backend),
    )) as client:
        assert client.get_session_status()["user"]["oid"] == "operator"
        assert client.request("POST", "/api/v1/console/actions/portal/pbi-sync").status_code == 200
        client.logout()
        assert not client._client.cookies
        assert len(requests) == 3


def test_audit_worker_preserves_events_and_themes_across_processes(tmp_path, monkeypatch):
    executable = os.environ.get("REDIS_SERVER_BIN") or shutil.which("redis-server")
    if not executable:
        pytest.skip("A local redis-server is required for the worker process test.")
    monkeypatch.setenv("ENVIRONMENT", "development")
    snapshot = tmp_path / "console.duckdb"
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ac-redis-") as folder:
        socket = Path(folder) / "redis.sock"
        with subprocess.Popen(
            [executable, "--port", "0", "--unixsocket", str(socket), "--unixsocketperm", "700",
             "--dir", folder, "--appendonly", "yes", "--appendfsync", "always"],
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
        ) as server:
            redis = LiveRedisClient(f"unix://{socket}")
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and server.poll() is None:
                    try:
                        if redis.ping():
                            break
                    except RedisError:
                        time.sleep(0.05)
                else:
                    pytest.fail("Disposable Redis did not start.")
                monkeypatch.setenv("REDIS_URL", f"unix://{socket}")
                monkeypatch.setenv("SNAPSHOT_DB_PATH", str(snapshot))
                for name in (
                    "DATABRICKS_HOST", "DATABRICKS_WAREHOUSE_ID", "WAREHOUSE_SYNC_CATALOG",
                    "WAREHOUSE_SYNC_SCHEMA", "WAREHOUSE_SYNC_CLIENT_ID", "WAREHOUSE_SYNC_CLIENT_SECRET",
                ):
                    monkeypatch.delenv(name, raising=False)
                with closing(StateStore(redis_client=redis, snapshot_path=snapshot)) as writer:
                    writer.record_audit_event(
                        correlation_id="p3", environment="development", actor_email="operator@example.test",
                        actor_role="service_operator", action="sync", resource="catalog", outcome="success",
                        details={"token": "fixture-value", "note": "visible"},
                    )
                    ThemePreferenceStore(writer.outbox, writer.db_manager, principal_id="operator").save("dark")
                    other_app = WriteBehindStore(redis)
                    other_app.write_upsert("foreign_records", "id", {"id": "separate"})
                    for _ in range(2):
                        subprocess.run([sys.executable, "-m", "src.worker", "--once"], cwd=ROOT, check=True, timeout=20)
                    assert writer.list_audit_events(correlation_id="p3")[0]["details"] == {
                        "token": "[REDACTED]", "note": "visible",
                    }
                    assert ConsoleThemePreferences(writer, "operator").load() == "dark"
                    assert redis.xlen(writer.dlq_stream) == 0
                    assert redis.xlen(other_app.stream_name) == 1
            finally:
                redis.raw_client.close()
                if server.poll() is None:
                    server.terminate()
                    server.wait(timeout=5)


def test_staging_worker_requires_warehouse_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("WAREHOUSE_SYNC_CLIENT_SECRET", raising=False)
    with closing(StateStore(redis_client=InMemoryRedisClient(), snapshot_path=tmp_path / "empty.duckdb")) as store:
        with pytest.raises(RuntimeError, match="OAuth service principal"):
            build_worker(store)


def test_cutover_preserves_audit_ids_and_resanitizes_details(tmp_path):
    backup = tmp_path / "audit.sqlite"
    with closing(sqlite3.connect(backup)) as conn:
        conn.executescript("""
            CREATE TABLE console_audit_log (
              event_id TEXT PRIMARY KEY, correlation_id TEXT, service TEXT, environment TEXT,
              actor_email TEXT, actor_role TEXT, action TEXT, resource TEXT, outcome TEXT,
              created_at TEXT, details_json TEXT
            );
            INSERT INTO console_audit_log VALUES
              ('legacy-1', 'legacy-correlation', 'admin-console', 'development', 'operator@example.test',
              'service_operator', 'sync', 'catalog', 'success', '2026-12-01T00:00:00Z',
              '{"client_secret":"fixture","counts":12}');
        """)
    with closing(StateStore(redis_client=InMemoryRedisClient(), snapshot_path=tmp_path / "state.duckdb")) as store:
        rows = read_audit_backup(backup)
        assert import_audit(store, rows) == 1
        assert import_audit(store, rows) == 0
        assert store.list_audit_events(correlation_id="legacy-correlation")[0]["details"] == {
            "client_secret": "[REDACTED]", "counts": 12,
        }


def test_helm_uses_private_ingress_and_isolates_worker_credentials(tmp_path):
    helm = shutil.which("helm")
    if not helm:
        pytest.skip("Helm is required to verify the rendered chart.")
    target = tmp_path / "app/charts/admin-console"
    shutil.copytree(ROOT / "charts/admin-console", target, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
    shutil.copytree(ROOT.parent / "data-platform-common/charts/platform-app", tmp_path / "data-platform-common/charts/platform-app")
    subprocess.run([helm, "dependency", "build", str(target)], check=True, timeout=20)
    subprocess.run([helm, "lint", "--strict", str(target)], check=True, timeout=20)
    digest = "sha256:" + "b" * 64
    render = subprocess.check_output(
        [helm, "template", "console", str(target), "--set-string", f"image.digest={digest}"], text=True, timeout=20,
    )
    docs = [doc for doc in yaml.safe_load_all(render) if doc]
    deployments = {
        d["metadata"]["labels"]["app.kubernetes.io/component"]: d["spec"] for d in docs if d["kind"] == "Deployment"
    }
    assert set(deployments) == {"api", "ui", "sync-worker"}
    for name, spec in deployments.items():
        container = spec["template"]["spec"]["containers"][0]
        assert container["image"].endswith(f"@{digest}")
        env = {item["name"] for item in container["env"]}
        assert ("WAREHOUSE_SYNC_CLIENT_SECRET" in env) == (name == "sync-worker")
        assert ("ADMIN_CONSOLE_CLIENT_SECRET" in env) == (name == "api")
        snapshot = next(mount for mount in container["volumeMounts"] if mount["name"] == "data-volume")
        assert snapshot["readOnly"] == (name != "sync-worker")
    assert deployments["sync-worker"]["strategy"]["type"] == "Recreate"
    assert deployments["sync-worker"]["template"]["spec"]["containers"][0]["command"] == ["python", "-m", "src.worker"]
    ingress = next(doc for doc in docs if doc["kind"] == "Ingress")
    assert ingress["spec"]["ingressClassName"] == "internal-nginx"
    assert ingress["metadata"]["annotations"]["nginx.ingress.kubernetes.io/affinity"] == "cookie"
    paths = {path["path"]: path["backend"]["service"]["name"] for path in ingress["spec"]["rules"][0]["http"]["paths"]}
    assert paths == {"/": "admin-console-ui", "/api/v1/auth": "admin-console-api"}
    network = next(doc for doc in docs if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == "admin-console-sync-worker")
    assert network["spec"]["ingress"] == []


def test_console_rejects_cleartext_backend(monkeypatch):
    monkeypatch.setattr("src.ui.client.get_environment", lambda: "production")
    with pytest.raises(RuntimeError, match="HTTPS"):
        ConsoleBackendClient("http://admin-console-api:8010")
