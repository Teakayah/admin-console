"""Tests for Redis write-behind outbox, RO DuckDB snapshot rebuild, DLQ retry, and theme prefs."""
from __future__ import annotations

from platform_core.preferences import ThemePreferenceStore
from platform_core.sync_worker import DEFAULT_DLQ_STREAM, InMemoryWarehouseSink

from src.store import get_store


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_audit_write_behind_sync_worker_and_ro_duckdb_snapshot(console_env, tmp_path):
    client, _ = console_env
    store = get_store()
    sink = InMemoryWarehouseSink()
    worker = store.create_sync_worker(sink=sink)

    # Dispatch an audited action -> writes to Redis overlay + stream:pending_sync
    resp = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": "corr-wb-1"},
    )
    assert resp.status_code == 200
    assert store.redis.xlen("stream:pending_sync") == 1
    assert len(store.list_audit_events(correlation_id="corr-wb-1")) == 1

    # Drain to warehouse sink + rebuild RO DuckDB snapshot + prune overlay
    drain = worker.drain_once()
    assert drain.acked == 1
    assert drain.dlq == 0

    snap_path = tmp_path / "admin_console_ro.duckdb"
    rebuild = worker.rebuild_ro_snapshot(
        snap_path,
        ["console_audit_log"],
        duckdb_manager=store.db_manager,
    )
    assert rebuild.table_counts["console_audit_log"] == 1
    assert rebuild.pruned_counts["console_audit_log"] == 1
    assert store.redis.hgetall("overlay:console_audit_log") == {}

    # Read still returns the durable event from RO DuckDB snapshot
    events = store.list_audit_events(correlation_id="corr-wb-1")
    assert len(events) == 1
    assert events[0]["action"] == "portal.pbi_sync"


def test_dlq_inspection_and_retry_rbac_and_requeue(console_env):
    client, _ = console_env
    store = get_store()

    # Seed a DLQ entry in Redis stream:pending_sync:dlq
    dlq_id = store.redis.xadd(
        DEFAULT_DLQ_STREAM,
        {
            "op": "upsert",
            "table": "console_audit_log",
            "pk_field": "event_id",
            "pk_value": "ac-dlq-1",
            "payload_json": '{"event_id": "ac-dlq-1"}',
            "updated_at": "2026-12-01T20:00:00Z",
            "actor": "ops@research-org.ca",
            "correlation_id": "corr-dlq-1",
            "attempts": "3",
            "error": "Warehouse timeout",
            "failed_at": "2026-12-01T20:01:00Z",
        },
    )

    # operations_viewer can inspect DLQ, cannot retry
    view = client.get("/api/v1/console/dlq?env=development", headers=_auth("mock-ops-viewer"))
    assert view.status_code == 200
    assert len(view.json()["entries"]) == 1
    assert view.json()["entries"][0]["dlq_id"] == dlq_id

    denied = client.post(
        f"/api/v1/console/actions/dlq/{dlq_id}/retry?env=development",
        headers=_auth("mock-ops-viewer"),
    )
    assert denied.status_code == 403

    # service_operator can retry DLQ entry -> moved back to stream:pending_sync
    retried = client.post(
        f"/api/v1/console/actions/dlq/{dlq_id}/retry?env=development",
        headers={**_auth("mock-service-operator"), "Idempotency-Key": "idem-dlq-1"},
    )
    assert retried.status_code == 200
    assert store.redis.xlen(DEFAULT_DLQ_STREAM) == 0
    # Requeued DLQ item + outbox.dlq_retry audit event
    assert store.redis.xlen("stream:pending_sync") == 2
    entries = store.redis.xrange("stream:pending_sync")
    assert any(fields.get("pk_value") == "ac-dlq-1" for _sid, fields in entries)


def test_theme_preference_store_roundtrip(console_env):
    store = get_store()
    prefs = ThemePreferenceStore(store.outbox, store.db_manager, principal_id="oid-mock-admin")
    assert prefs.load() is None
    prefs.save("dark")
    assert prefs.load() == "dark"
