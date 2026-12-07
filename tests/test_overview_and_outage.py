"""Overview fan-out, partial outage resilience, stale timestamps, and unified audit tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_notification_follow_is_scoped_and_delivers_only_events_after_follow(console_env):
    client, sim = console_env
    route = "/api/v1/console/table-api/follow?env=development"
    status = "/api/v1/console/table-api/status?env=development"
    viewer = _auth("mock-ops-viewer")
    other = _auth("mock-service-operator")

    assert client.put(route, json={"following": True}).status_code == 401
    assert client.put(route.replace("development", "missing"), headers=viewer, json={"following": True}).status_code == 404
    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    following = client.put(route, headers=viewer, json={"following": True})
    assert following.status_code == 200 and following.json()["following"] is True
    assert client.get(route.replace("development", "production"), headers=viewer).json()["following"] is False
    assert client.get(route, headers=other).json()["following"] is False
    now = datetime.now(timezone.utc)
    sim.table_api_notifications = [
        {"id": letter * 64, "state": "firing", "code": "sync_stale", "occurred_at": moment.isoformat(),
         "internal_detail": "sensitive"}
        for letter, moment in (("a", before), ("b", now))
    ]
    data = client.get(status, headers=viewer).json()["metrics"]["notification_events"]
    assert data == [{"id": "b" * 64, "state": "firing", "code": "sync_stale", "occurred_at": now.isoformat()}]
    assert "notification_events" not in client.get(status, headers=other).json()["metrics"]
    assert client.put(route, headers=viewer, json={"following": False}).json()["following"] is False
    assert "notification_events" not in client.get(status, headers=viewer).json()["metrics"]

    session = client.post("/api/v1/auth/mock-login", json={"persona": "mock-ops-viewer"})
    csrf = session.json()["csrf_token"]
    assert client.put(route, json={"following": True}).status_code == 403
    assert client.put(route, json={"following": True}, headers={"X-CSRF-Token": csrf}).status_code == 200


def test_environments_list_and_healthy_overview(console_env):
    client, _ = console_env
    envs = client.get("/api/v1/console/environments", headers=_auth("mock-service-operator"))
    assert envs.status_code == 200
    names = {e["name"]: e for e in envs.json()}
    assert {"development", "staging", "production"} <= set(names)
    assert names["development"]["can_operate"] is True
    assert names["development"]["can_admin_brand"] is False

    ov = client.get("/api/v1/console/overview?env=development", headers=_auth("mock-ops-viewer"))
    assert ov.status_code == 200
    body = ov.json()
    assert body["overall_status"] == "healthy"
    assert len(body["services"]) == 3
    for panel in body["services"]:
        assert panel["status"] == "healthy"
        assert panel["stale"] is False
        assert panel["last_successful_at"] is not None
        assert panel["diagnostics_url"].endswith("/health/ready")
        assert panel["readiness"]["status"] == "ready"
        assert panel["readiness"]["http_status"] == 200
    table = next(panel for panel in body["services"] if panel["service"] == "table_data_api")
    assert table["readiness"] == {"status": "ready", "http_status": 200, "store_ok": True}


def test_partial_outage_isolates_failed_panels_and_preserves_stale_timestamp(console_env):
    client, sim = console_env

    # 1. Seed initial healthy snapshot for all 3 services
    first = client.get("/api/v1/console/overview?env=development", headers=_auth("mock-ops-viewer"))
    assert first.status_code == 200
    first_panels = {p["service"]: p for p in first.json()["services"]}
    dict_last_ok = first_panels["dictionary_api"]["last_successful_at"]
    table_last_ok = first_panels["table_data_api"]["last_successful_at"]
    assert dict_last_ok and table_last_ok

    # 2. Simulate timeout on Dictionary API and 503 on Table Data API while Portal stays healthy
    sim.dictionary_fail = True
    sim.table_api_fail = True

    second = client.get("/api/v1/console/overview?env=development", headers=_auth("mock-ops-viewer"))
    assert second.status_code == 200
    body = second.json()
    assert body["overall_status"] == "degraded"
    panels = {p["service"]: p for p in body["services"]}

    # Portal remains healthy
    assert panels["portal"]["status"] == "healthy"
    assert panels["portal"]["stale"] is False
    assert panels["dictionary_api"]["readiness"]["status"] == "unavailable"
    assert panels["table_data_api"]["readiness"] == {"status": "not_ready", "http_status": 503, "store_ok": False}

    # Only failed services become unavailable + stale, preserving last_successful_at & diagnostics link
    for failed_key, expected_ts in [
        ("dictionary_api", dict_last_ok),
        ("table_data_api", table_last_ok),
    ]:
        p = panels[failed_key]
        assert p["status"] == "unavailable"
        assert p["stale"] is True
        assert p["last_successful_at"] == expected_ts
        assert p["last_failure"]
        assert p["diagnostics_url"].endswith("/health/ready")


def test_table_api_status_is_scoped_and_preserves_last_healthy_check(console_env):
    client, sim = console_env
    route = "/api/v1/console/table-api/status"
    viewer = _auth("mock-ops-viewer")
    assert client.get(route).status_code == 401
    assert client.get(route, params={"env": "missing"}, headers=viewer).status_code == 404
    assert not sim.call_counts

    first = client.get(route, headers=viewer)
    assert first.status_code == 200
    panel = first.json()
    assert panel["service"] == "table_data_api"
    assert panel["status"] == "healthy"
    assert panel["http_status"] == 200
    assert panel["probe_latency_ms"] >= 0
    assert panel["metrics"]["queued_exports"] == 2

    sim.table_api_fail = True
    second = client.get(route, headers=viewer)
    assert second.status_code == 200
    assert second.json()["stale"] is True
    assert second.json()["http_status"] == 503
    assert second.json()["last_successful_at"] == panel["last_successful_at"]
    assert sim.call_counts == {"table_api_status": 2}


def test_unified_audit_aggregation_and_partial_outage_tolerance(console_env):
    client, sim = console_env
    corr_a = "corr-audit-alpha"
    corr_b = "corr-audit-beta"

    client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": corr_a},
    )
    client.post(
        "/api/v1/console/actions/dictionary/sync?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": corr_b},
    )

    # Filter by correlation_id across console + downstream services
    resp = client.get(
        f"/api/v1/console/audit?env=development&correlation_id={corr_a}",
        headers=_auth("mock-ops-viewer"),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] >= 2
    assert all(ev["correlation_id"] == corr_a for ev in data["events"])
    services_present = {ev["service"] for ev in data["events"]}
    assert "admin-console" in services_present
    assert "portal" in services_present

    # Partial outage during audit query still returns healthy services + console log
    sim.table_api_fail = True
    resp_partial = client.get(
        "/api/v1/console/audit?env=development",
        headers=_auth("mock-ops-viewer"),
    )
    assert resp_partial.status_code == 200
    pdata = resp_partial.json()
    assert pdata["unavailable_services"] == ["table_data_api"]
    assert pdata["total"] >= 2
