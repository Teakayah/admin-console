"""Tests for 409 environment mismatch, Idempotency-Key, X-Correlation-ID, and action proxies."""
from __future__ import annotations

from src.config import DEFAULT_DARK_TOKENS, DEFAULT_LIGHT_TOKENS


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_wrong_environment_returns_409_before_and_after_dispatch(console_env):
    client, sim = console_env

    # 1. Mismatched query env vs X-Target-Environment header -> 409 in Console BEFORE dispatch
    resp = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=staging",
        headers={**_auth("mock-service-operator"), "X-Target-Environment": "production"},
    )
    assert resp.status_code == 409
    assert sim.call_counts.get("pbi_sync", 0) == 0

    # 2. Unknown target env -> 409
    unknown = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=sandbox",
        headers=_auth("mock-service-operator"),
    )
    assert unknown.status_code == 409

    # 3. Downstream rejects mismatched environment -> Console surfaces 409 and records conflict audit
    sim.environment = "staging"  # downstream expects staging while Console targets development
    downstream_409 = client.post(
        "/api/v1/console/actions/portal/pbi-sync?env=development",
        headers={**_auth("mock-service-operator"), "X-Correlation-ID": "corr-env-409"},
    )
    assert downstream_409.status_code == 409

    audit = client.get(
        "/api/v1/console/audit?env=development&correlation_id=corr-env-409",
        headers=_auth("mock-ops-viewer"),
    )
    assert audit.status_code == 200
    assert any(ev["outcome"] == "conflict" for ev in audit.json()["events"])


def test_idempotency_key_deduplicates_retries_and_rejects_payload_reuse(console_env):
    client, sim = console_env

    headers = {
        **_auth("mock-service-operator"),
        "Idempotency-Key": "idem-dict-sync-001",
        "X-Correlation-ID": "corr-idem-1",
    }
    first = client.post("/api/v1/console/actions/dictionary/sync?env=development", headers=headers)
    assert first.status_code == 200
    assert first.json()["idempotent_replay"] is False
    assert first.json()["downstream_result"]["job_id"] == "job-101"
    assert sim.call_counts.get("dict_sync") == 1

    # Second call with same Idempotency-Key returns cached result WITHOUT re-hitting downstream
    second = client.post(
        "/api/v1/console/actions/dictionary/sync?env=development",
        headers={**_auth("mock-service-operator"), "Idempotency-Key": "idem-dict-sync-001"},
    )
    assert second.status_code == 200
    assert second.json()["idempotent_replay"] is True
    assert second.json()["downstream_result"]["job_id"] == "job-101"
    assert sim.call_counts.get("dict_sync") == 1

    # Reusing same Idempotency-Key with a DIFFERENT payload -> 409 Conflict
    conflict = client.post(
        "/api/v1/console/actions/dictionary/sync?env=development",
        headers=headers,
        json={"full_refresh": True},
    )
    assert conflict.status_code == 409


def test_correlation_id_echoed_and_propagated_for_all_service_operator_actions(console_env):
    client, _ = console_env
    cid = "corr-ops-trace-42"
    hdrs = {**_auth("mock-service-operator"), "X-Correlation-ID": cid}

    r1 = client.post("/api/v1/console/actions/dictionary/sync/retry/job-77?env=development", headers=hdrs)
    assert r1.status_code == 200
    assert r1.headers["X-Correlation-ID"] == cid

    r2 = client.post("/api/v1/console/actions/dictionary/groups-cache/flush?env=development", headers=hdrs)
    assert r2.status_code == 200
    assert r2.headers["X-Correlation-ID"] == cid

    r3 = client.post("/api/v1/console/actions/table-api/exports/exp-001/cancel?env=development", headers=hdrs)
    assert r3.status_code == 200
    assert r3.json()["downstream_result"]["status"] == "cancelled"


def test_branding_preview_publish_restore_reset_and_active_fallback(console_env):
    client, sim = console_env

    # Active brand returns Portal's live tokens
    active = client.get("/api/v1/console/brand/active?env=development")
    assert active.status_code == 200
    assert active.json()["source"] == "portal"

    # Preview & Publish v2
    payload = {
        "company_name": "Northstar Analytics",
        "logo_url": "/logo-mark.svg",
        "logo_alt_en": "Northstar",
        "logo_alt_fr": "Northstar",
        "default_theme_mode": "dark",
        "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
        "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    }
    prev = client.post(
        "/api/v1/console/brand/preview?env=development",
        json=payload,
        headers=_auth("mock-brand-admin"),
    )
    assert prev.status_code == 200
    assert prev.json()["downstream_result"]["valid"] is True

    pub = client.post(
        "/api/v1/console/brand/publish?env=development",
        json=payload,
        headers=_auth("mock-brand-admin"),
    )
    assert pub.status_code == 200
    assert pub.json()["downstream_result"]["version"] == 2

    profiles = client.get("/api/v1/console/brand/profiles?env=development", headers=_auth("mock-brand-admin"))
    assert profiles.status_code == 200
    assert len(profiles.json()) == 2

    # Restore v1 -> creates v3
    restored = client.post(
        "/api/v1/console/brand/restore/1?env=development",
        headers=_auth("mock-brand-admin"),
    )
    assert restored.status_code == 200
    assert restored.json()["downstream_result"]["company_name"] == "Data Platform"

    # Reset -> creates v4
    reset = client.post(
        "/api/v1/console/brand/reset?env=development",
        headers=_auth("mock-brand-admin"),
    )
    assert reset.status_code == 200

    # Fallback when Portal is down
    sim.portal_fail = True
    fallback = client.get("/api/v1/console/brand/active?env=development")
    assert fallback.status_code == 200
    assert fallback.json()["source"] == "fallback"


def test_access_approver_governance_proxies(console_env):
    client, _ = console_env
    hdrs = _auth("mock-access-approver")

    reqs = client.get("/api/v1/console/access-requests?env=development", headers=hdrs)
    assert reqs.status_code == 200 and len(reqs.json()) == 1

    dec = client.put(
        "/api/v1/console/access-requests/req-1?env=development",
        json={"status": "approved"},
        headers=hdrs,
    )
    assert dec.status_code == 200
    assert dec.json()["downstream_result"]["status"] == "approved"

    ds = client.post(
        "/api/v1/console/table-api/datasets?env=development",
        json={"catalog": "main", "schema": "hr", "table": "headcount", "classification": "restricted"},
        headers=hdrs,
    )
    assert ds.status_code == 200
    assert len(client.get("/api/v1/console/table-api/datasets?env=development", headers=hdrs).json()) == 2

    wl = client.post(
        "/api/v1/console/table-api/workloads?env=development",
        json={"entra_app_id": "app-bi", "uc_principal": "sp_bi", "allowed_datasets": ["main.hr.headcount"]},
        headers=hdrs,
    )
    assert wl.status_code == 200
    wl_id = wl.json()["downstream_result"]["workload_id"]

    wl_del = client.delete(
        f"/api/v1/console/table-api/workloads/{wl_id}?env=development",
        headers=hdrs,
    )
    assert wl_del.status_code == 200

    quotas = client.put(
        "/api/v1/console/table-api/quotas?env=development",
        json={"warehouse_max_concurrency": 32},
        headers=hdrs,
    )
    assert quotas.status_code == 200
    assert quotas.json()["downstream_result"]["warehouse_max_concurrency"] == 32

    ob = client.get("/api/v1/console/table-api/onboarding?env=development", headers=hdrs)
    assert ob.status_code == 200
    assert ob.json()["delegated_scope"] == "TableData.Read"
