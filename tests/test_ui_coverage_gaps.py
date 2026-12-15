"""Coverage tests for Admin Console Table API BFF ops and Streamlit UI panels."""
from __future__ import annotations

from typing import Any

import httpx
from streamlit.testing.v1 import AppTest

from src.http_client import register_service_transport
from src.store import get_store


def _click(at: AppTest, key: str) -> None:
    btn = next((b for b in at.button if b.key == key), None)
    assert btn is not None, f"Missing button key={key}; keys={[b.key for b in at.button]}"
    btn.click()


def test_table_api_ops_bff_error_and_cache_routes(console_env) -> None:
    client, _sim = console_env
    approver_hdrs = {"Authorization": "Bearer mock-access-approver"}
    viewer_hdrs = {"Authorization": "Bearer mock-ops-viewer"}
    idem_hdrs = {**approver_hdrs, "Idempotency-Key": "idem-cov-1"}

    # Warm, invalidate, hot-queries routes
    warm = client.post(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards/cache/warm?env=development",
        json={"trigger": "manual"},
        headers=idem_hdrs,
    )
    assert warm.status_code == 200

    inv = client.post(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards/cache/invalidate?env=development",
        headers={**approver_hdrs, "Idempotency-Key": "idem-cov-2"},
    )
    assert inv.status_code == 200

    hot = client.get(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards/cache/hot-queries?env=development",
        headers=viewer_hdrs,
    )
    assert hot.status_code == 200

    # Downstream 403 error records audit outcome='denied'
    from fastapi import FastAPI, HTTPException

    err_app = FastAPI()

    @err_app.post("/api/v1/admin/datasets/{dataset_id}/try-query")
    async def _deny(dataset_id: str):
        raise HTTPException(403, f"Denied {dataset_id}")

    register_service_transport("http://localhost:8090", httpx.ASGITransport(app=err_app))
    r_deny = client.post(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards/try-query?env=development",
        json={"page_size": 2},
        headers=approver_hdrs,
    )
    assert r_deny.status_code == 403

    # Downstream unreachable records audit outcome='unavailable'
    def _refused(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    register_service_transport("http://localhost:8090", httpx.MockTransport(_refused))
    r_down = client.post(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards/try-query?env=development",
        json={"page_size": 2},
        headers=approver_hdrs,
    )
    assert r_down.status_code == 503

    events = get_store().list_audit_events(limit=25)
    outcomes = {ev["outcome"] for ev in events if ev["action"] == "table_api.dataset_try_query"}
    assert {"denied", "unavailable"} <= outcomes


def test_data_apis_sandbox_widgets_via_apptest() -> None:
    def _run_sandbox() -> None:
        from dataclasses import dataclass
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script

        from src.ui.data_apis_sandbox import (
            render_curation_controls,
            render_handoff_card,
            render_try_query_sandbox,
        )

        @dataclass
        class _FakeResp:
            status_code: int
            payload: dict[str, Any]

            def json(self) -> dict[str, Any]:
                return self.payload

        class _FakeClient:
            def __init__(self) -> None:
                self.fail = False

            def request(self, method: str, path: str, **kwargs: Any) -> _FakeResp:
                if self.fail:
                    return _FakeResp(403, {"detail": "Denied by UC"})
                return _FakeResp(
                    200,
                    {
                        "x_cache": "HIT",
                        "latency_ms": 9,
                        "x_data_freshness": "2026-12-12T06:00:00Z",
                        "etag": 'W/"e1"',
                        "masked_columns": ["email"],
                        "applied_row_filters": {"region": ["NA"]},
                        "columns": ["id", "amount"],
                        "rows": [{"id": "1", "amount": 50}],
                    },
                )

        import streamlit as st

        client = st.session_state.setdefault("_client", _FakeClient())
        render_curation_controls(["id", "amount"], existing={"primary_key_column": "legacy_pk"}, key_prefix="sbx", locale="en")
        render_handoff_card("c.s.t", columns=["id", "amount"], docs_url="https://docs.example.test/swagger", locale="en")
        render_try_query_sandbox(client, env_name="development", dataset_id="c.s.t", columns=["id", "amount"], locale="en", key_prefix="sbx_try")

    at = AppTest.from_function(_run_sandbox).run()
    assert not at.exception
    # Enter invalid JSON to exercise parse warning fallback
    ta = next(w for w in at.text_area if w.key == "sbx_forced_json")
    ta.set_value("{bad json")
    _click(at, "sbx_try_run_btn")
    at = at.run()
    assert not at.exception
    assert at.warning
    assert at.session_state["sbx_try_last_result"]["x_cache"] == "HIT"

    # Now simulate 403 error from try-query
    at.session_state["_client"].fail = True
    _click(at, "sbx_try_run_btn")
    at = at.run()
    assert not at.exception and at.error


def test_data_apis_hub_all_subtabs_and_actions_via_apptest() -> None:
    def _run_hub() -> None:
        from dataclasses import dataclass
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script
        import streamlit as st
        from src.ui.data_apis import render_data_apis_hub

        @dataclass
        class _FakeResp:
            status_code: int
            payload: Any

            def json(self) -> Any:
                return self.payload

        class _FakeClient:
            def __init__(self) -> None:
                self.requests: list[tuple[str, str]] = []
                self.fail_mut = False

            def get_table_api_follow(self, _env: str) -> dict[str, Any]:
                return {"following": False, "browser_scope": "scope-1"}

            def set_table_api_follow(self, _env: str, following: bool) -> dict[str, Any]:
                return {"following": following, "browser_scope": "scope-1"}

            def get_table_api_status(self, _env: str, **_kw: Any) -> dict[str, Any]:
                return {
                    "status": "unavailable",
                    "stale": True,
                    "checked_at": "2026-12-12T20:00:00Z",
                    "probe_latency_ms": 12,
                    "http_status": 503,
                    "readiness": {},
                    "history": [],
                    "metrics": {},
                }

            def request(self, method: str, path: str, **_kw: Any) -> _FakeResp:
                self.requests.append((method, path))
                if method in {"POST", "PUT", "DELETE"} and self.fail_mut:
                    return _FakeResp(400, {"detail": "Invalid update"})
                if path.endswith("/datasets"):
                    return _FakeResp(
                        200,
                        [
                            {
                                "dataset_id": "prod_catalog.finance.gl_transactions",
                                "catalog_name": "prod_catalog",
                                "schema_name": "finance",
                                "table_name": "gl_transactions",
                                "classification": "internal",
                                "approval_status": "approved",
                                "allowed_columns": ["transaction_id", "amount"],
                                "allowed_entra_groups": ["finance_group"],
                                "cache_scope": "group_shared",
                                "cache_ttl_seconds": 3600,
                                "steward_email": "fin@contoso.com",
                            }
                        ],
                    )
                if path.endswith("/workloads"):
                    return _FakeResp(
                        200,
                        [
                            {
                                "workload_id": "wl-1",
                                "entra_app_id": "app-1",
                                "uc_principal": "bi_svc",
                                "allowed_datasets": ["prod_catalog.finance.gl_transactions"],
                                "status": "active",
                            }
                        ],
                    )
                if path.endswith("/quotas"):
                    return _FakeResp(
                        200,
                        {
                            "max_concurrent_queries_per_caller": 10,
                            "max_concurrent_exports_per_caller": 3,
                            "warehouse_max_concurrency": 20,
                            "default_query_timeout_seconds": 30,
                        },
                    )
                if path.endswith("/onboarding"):
                    return _FakeResp(200, {"delegated_scope": "TableData.Read", "workload_role": "TableData.Workload.Read", "docs_url": "https://api.local/docs"})
                if path.endswith("/preflight"):
                    return _FakeResp(200, {"downstream_result": {"overall_status": "pass", "ready_to_serve": True, "checks": []}})
                if "/api-monitor" in path or "/cache-metrics" in path or "/table-api/alerts" in path:
                    return _FakeResp(200, {"metrics": {}, "cache_metrics": {"dataset_cache_metrics": {}}, "alerts": []})
                return _FakeResp(200, {"correlation_id": "cid-hub-1", "downstream_result": {}})

        client = st.session_state.setdefault("_hub_client", _FakeClient())
        render_data_apis_hub(
            client,  # type: ignore[arg-type]
            env_name="development",
            env_label="Development",
            can_approve_access=True,
            can_operate=True,
            primary_role="admin",
            docs_url="https://api.local/docs",
            locale="en",
        )

    at = AppTest.from_function(_run_hub, default_timeout=15).run()
    assert not at.exception

    # Toggle Edit Dataset and click Save -> Confirm -> Success
    _click(at, "data_apis_btn_edit")
    at = at.run()
    _click(at, "edit_ds_save_btn")
    at = at.run()
    assert "data_apis_pending_confirm" in at.session_state and at.session_state["data_apis_pending_confirm"]
    _click(at, "data_apis_confirm_ok")
    at = at.run()
    assert not at.exception and at.success

    # Exercise Snippets, Preflight, Try Query, Warm, and Cancel confirmation modal
    _click(at, "data_apis_btn_snippets")
    at = at.run()
    _click(at, "data_apis_btn_try_query")
    at = at.run()
    _click(at, "data_apis_btn_warm")
    at = at.run()
    _click(at, "data_apis_confirm_cancel")
    at = at.run()
    assert "data_apis_pending_confirm" not in at.session_state

    # Consumers subtab: register workload + quotas save
    _click(at, "data_apis_subtab_consumers")
    at = at.run()
    assert not at.exception
    _click(at, "data_apis_quotas_save_btn")
    at = at.run()
    at.session_state["_hub_client"].fail_mut = True
    _click(at, "data_apis_confirm_ok")
    at = at.run()
    assert at.error

    # Monitoring & Gateway subtabs
    _click(at, "data_apis_subtab_monitoring")
    at = at.run()
    assert not at.exception
    _click(at, "data_apis_subtab_gateway")
    at = at.run()
    assert not at.exception


def test_governance_audit_and_operations_panels_via_apptest() -> None:
    def _run_gov() -> None:
        from dataclasses import dataclass
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script
        from src.ui.governance import render_governance_panel

        @dataclass
        class _Resp:
            status_code: int
            payload: Any

            def json(self) -> Any:
                return self.payload

        class _Client:
            def request(self, method: str, path: str, **_kw: Any) -> _Resp:
                if path.endswith("/access-requests"):
                    return _Resp(200, [{"request_id": "req-1", "requester_email": "u@contoso.com", "workspace_name": "Finance", "status": "pending"}])
                if path.endswith("/datasets"):
                    return _Resp(200, [{"catalog_name": "main", "schema_name": "fin", "table_name": "gl", "classification": "internal", "approval_status": "approved"}])
                if path.endswith("/workloads"):
                    return _Resp(200, [{"workload_id": "w1", "entra_app_id": "app1", "uc_principal": "p1", "status": "active"}])
                if path.endswith("/quotas"):
                    return _Resp(200, {"max_concurrent_queries_per_caller": 5})
                return _Resp(200, {"correlation_id": "cid-gov-1"})

        render_governance_panel(
            _Client(),  # type: ignore[arg-type]
            env_name="development",
            can_approve_access=True,
            primary_role="access_approver",
            locale="en",
        )

    at = AppTest.from_function(_run_gov).run()
    assert not at.exception
    _click(at, "gov_approve_req-1")
    at = at.run()
    assert "gov_pending_confirm" in at.session_state and at.session_state["gov_pending_confirm"]
    _click(at, "gov_confirm_ok")
    at = at.run()
    assert not at.exception and at.success

    # Also exercise deny -> cancel
    _click(at, "gov_deny_req-1")
    at = at.run()
    assert "gov_pending_confirm" in at.session_state
    _click(at, "gov_confirm_cancel")
    at = at.run()
    assert "gov_pending_confirm" not in at.session_state

    # Audit panel with prefill, partial warning, and error response
    def _run_audit() -> None:
        from dataclasses import dataclass
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script
        import streamlit as st
        from src.ui.audit import render_audit_panel

        @dataclass
        class _Resp:
            status_code: int
            payload: Any

            def json(self) -> Any:
                return self.payload

        class _Client:
            def __init__(self) -> None:
                self.fail = False

            def request(self, *_a, **_kw) -> _Resp:
                if self.fail:
                    return _Resp(503, {"detail": "down"})
                return _Resp(
                    200,
                    {
                        "unavailable_services": ["portal"],
                        "events": [{"created_at": "t1", "correlation_id": "c1", "service": "table_data_api", "actor_email": "a@b.c", "actor_role": "admin", "action": "q", "resource": "r", "outcome": "success"}],
                    },
                )

        if "_audit_init" not in st.session_state:
            st.session_state["audit_prefill"] = {"service": "table_data_api", "action": "q", "correlation_id": "c1"}
            st.session_state["_audit_init"] = True
        client = st.session_state.setdefault("_aud_client", _Client())
        render_audit_panel(client, env_name="development", locale="en")  # type: ignore[arg-type]

    at_aud = AppTest.from_function(_run_audit).run()
    assert not at_aud.exception and at_aud.warning and at_aud.dataframe
    at_aud.session_state["_aud_client"].fail = True
    _click(at_aud, "audit_search_btn")
    at_aud = at_aud.run()
    assert at_aud.error

    # Branding panel read-only & restore button paths + Operations error dispatch
    def _run_ops_and_brand() -> None:
        from dataclasses import dataclass
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script
        from src.ui.branding import render_branding_panel
        from src.ui.operations import render_operations_panel
        from src.config import DEFAULT_BRAND_PROFILE

        @dataclass
        class _Resp:
            status_code: int
            payload: Any

            def json(self) -> Any:
                return self.payload

        class _Client:
            def request(self, *_a, **_kw) -> _Resp:
                return _Resp(500, {"detail": "dlq offline"})

        render_branding_panel(_Client(), env_name="development", active_brand=DEFAULT_BRAND_PROFILE, can_admin_brand=False, primary_role="operations_viewer", locale="en")  # type: ignore[arg-type]
        render_operations_panel(_Client(), env_name="development", can_operate=True, primary_role="service_operator", locale="en")  # type: ignore[arg-type]

    at_ob = AppTest.from_function(_run_ops_and_brand).run()
    assert not at_ob.exception
