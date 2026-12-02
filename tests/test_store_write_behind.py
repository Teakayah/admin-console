"""Tests for Redis write-behind outbox, RO DuckDB snapshot rebuild, DLQ retry, and theme prefs."""
from __future__ import annotations

from platform_core.preferences import ThemePreferenceStore
from platform_core.sync_worker import InMemoryWarehouseSink

from src.store import get_store
from tests.conftest import seed_dead_letter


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
    assert store.redis.xlen(store.outbox.stream_name) == 1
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
    assert store.redis.hgetall(store.outbox.overlay_key("console_audit_log")) == {}

    # Read still returns the durable event from RO DuckDB snapshot
    events = store.list_audit_events(correlation_id="corr-wb-1")
    assert len(events) == 1
    assert events[0]["action"] == "portal.pbi_sync"


def test_dlq_inspection_and_retry_rbac_and_requeue(console_env):
    client, _ = console_env
    store = get_store()

    dlq_id = seed_dead_letter(store, "ac-dlq-1")
    hidden_id = seed_dead_letter(store, "ac-dlq-staging", environment="staging")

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
    assert store.redis.xlen(store.dlq_stream) == 1
    assert store.retry_dlq_entry(hidden_id, environment="development") is None
    # Requeued DLQ item + outbox.dlq_retry audit event
    requeued = retried.json()["downstream_result"]["requeued_stream_id"]
    assert store.redis.xrange(store.outbox.stream_name, min=requeued, max=requeued)[0][1]["pk_value"] == "ac-dlq-1"
    replay = client.post(
        f"/api/v1/console/actions/dlq/{dlq_id}/retry?env=development",
        headers={**_auth("mock-service-operator"), "Idempotency-Key": "idem-dlq-1"},
    )
    assert replay.json()["idempotent_replay"] is True


def test_dead_letter_retry_keeps_a_newer_preference(console_env):
    store = get_store()
    prefs = ThemePreferenceStore(store.outbox, store.db_manager, principal_id="operator")
    prefs.save("dark")
    worker = store.create_sync_worker(sink=InMemoryWarehouseSink(fail_pks={"operator"}))
    for _ in range(3):
        worker.drain_once()
    failed = worker.inspect_dlq()[0]["dlq_id"]

    prefs.save("light")
    assert store.retry_dlq_entry(failed, environment="development") is None
    assert prefs.load() == "light"
    assert store.redis.xlen(store.dlq_stream) == 1


def test_theme_preference_store_roundtrip(console_env):
    store = get_store()
    prefs = ThemePreferenceStore(store.outbox, store.db_manager, principal_id="oid-mock-admin")
    assert prefs.load() is None
    prefs.save("dark")
    assert prefs.load() == "dark"
