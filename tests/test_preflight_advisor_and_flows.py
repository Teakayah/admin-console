"""Phase 4 & 5 UI and BFF tests for Preflight, Permission Sync, Cache Advisor, and Wizard fallback."""
from __future__ import annotations

from typing import Any

from streamlit.testing.v1 import AppTest



def test_bff_preflight_and_sync_permissions_proxies(console_env):
    client, sim = console_env
    approver_hdrs = {"Authorization": "Bearer mock-access-approver"}
    viewer_hdrs = {"Authorization": "Bearer mock-ops-viewer"}

    # 1. Viewer cannot call preflight or sync-permissions
    assert (
        client.post(
            "/api/v1/console/table-api/datasets/main.finance.grant_awards/preflight?env=development",
            json={"dry_run": True},
            headers=viewer_hdrs,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/console/table-api/datasets/sync-permissions?env=development",
            json={"dry_run": False},
            headers=viewer_hdrs,
        ).status_code
        == 403
    )

    # 2. Approver preflight returns structured pass report + audits
    pre = client.post(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards/preflight?env=development",
        json={"dry_run": True},
        headers=approver_hdrs,
    )
    assert pre.status_code == 200
    pre_res = pre.json()["downstream_result"]
    assert pre_res["overall_status"] == "pass"
    assert pre_res["ready_to_serve"] is True
    assert len(pre_res["checks"]) == 6

    # 3. Sync permissions without permissions_by_dataset pulls select_principals from Data Dictionary
    sim.datasets[0]["allowed_entra_groups"] = ["legacy_group"]
    sync = client.post(
        "/api/v1/console/table-api/datasets/sync-permissions?env=development",
        json={"dataset_ids": ["main.finance.grant_awards"], "dry_run": False},
        headers=approver_hdrs,
    )
    assert sync.status_code == 200
    sync_res = sync.json()["downstream_result"]
    assert sync_res["datasets_changed"] == 1
    assert sim.datasets[0]["allowed_entra_groups"] == ["finance_analysts", "research_analysts"]


def test_cache_optimization_advisor_flags_and_remediates_via_apptest(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("SNAPSHOT_DB_PATH", str(tmp_path / "advisor_ro.duckdb"))

    def _run_advisor():
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script

        import streamlit as st
        from src.ui.cache_advisor import render_cache_advisor

        calls = st.session_state.setdefault("_test_calls", [])

        class _Resp:
            def __init__(self, status_code: int, payload: Any) -> None:
                self.status_code = status_code
                self._payload = payload

            def json(self) -> Any:
                return self._payload

        class _FakeClient:
            def request(self, method: str, path: str, **kwargs):
                calls.append((method, path, kwargs.get("json_body")))
                if path.endswith("/table-api/datasets"):
                    return _Resp(
                        200,
                        [
                            {
                                "dataset_id": "main.finance.grant_awards",
                                "catalog_name": "main",
                                "schema_name": "finance",
                                "table_name": "grant_awards",
                                "permission_mode": "catalog_sync",
                                "allowed_entra_groups": ["legacy_group"],
                                "warmup_enabled": False,
                                "warmup_queries": [],
                            }
                        ],
                    )
                if path.endswith("/hot-queries"):
                    return _Resp(
                        200,
                        [{"shape_id": "s1", "columns": ["award_id", "amount"], "filters": [], "page_size": 50, "count": 19}],
                    )
                if path.endswith("/permissions"):
                    return _Resp(200, {"select_principals": ["finance_analysts", "research_analysts"]})
                if path.endswith("/sync-permissions"):
                    return _Resp(200, {"downstream_result": {"datasets_changed": 1}})
                return _Resp(200, {})

        metrics = {
            "cache_metrics": {
                "dataset_cache_metrics": {
                    "main.finance.grant_awards": {
                        "requests": 20,
                        "hit_rate_pct": 10.0,
                        "bypasses": 3,
                        "miss_p95_ms": 820,
                    }
                }
            }
        }
        render_cache_advisor(
            _FakeClient(),  # type: ignore[arg-type]
            env_name="development",
            metrics=metrics,
            can_operate=True,
            locale="en",
        )

    at = AppTest.from_function(_run_advisor).run()
    assert not at.exception
    html_text = " ".join(getattr(el, "body", "") or getattr(el, "value", "") for el in at.get("html"))
    assert "Low hit rate" in html_text
    assert "bypass" in html_text.lower()
    assert "820 ms" in html_text
    assert "Unpinned hot query" in html_text
    assert "Permissions drifted" in html_text or "drifted" in html_text.lower()

    sync_btn = next(b for b in at.button if b.key == "cache_advisor_sync_perms_btn")
    sync_btn.click()
    at2 = at.run()
    assert not at2.exception
    assert any(c[1].endswith("/sync-permissions") for c in at2.session_state["_test_calls"])

    pin_btn = next(b for b in at2.button if str(b.key).startswith("cache_advisor_pin_0_"))
    pin_btn.click()
    at3 = at2.run()
    assert not at3.exception
    put_calls = [
        c
        for c in at3.session_state["_test_calls"]
        if c[0] == "PUT" and c[1].endswith("/table-api/datasets/main.finance.grant_awards")
    ]
    assert put_calls and put_calls[0][2]["warmup_enabled"] is True


def test_wizard_manual_fallback_when_dictionary_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("SNAPSHOT_DB_PATH", str(tmp_path / "wiz_offline.duckdb"))

    def _run_wiz():
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script

        from src.ui.data_apis_wizard import render_publish_wizard

        class _Resp:
            def __init__(self, status_code: int, payload: Any) -> None:
                self.status_code = status_code
                self._payload = payload

            def json(self) -> Any:
                return self._payload

        class _OfflineDictClient:
            def request(self, _method: str, path: str, **_kwargs):
                if "/dictionary/" in path:
                    return _Resp(503, {"detail": "Dictionary offline"})
                return _Resp(200, [])

        render_publish_wizard(
            _OfflineDictClient(),  # type: ignore[arg-type]
            env_name="development",
            workloads=[],
            docs_url=None,
            locale="en",
        )

    at = AppTest.from_function(_run_wiz).run()
    assert not at.exception
    keys = {ti.key for ti in at.text_input}
    assert {"wiz_cat", "wiz_sch", "wiz_tbl", "wiz_cols_raw"}.issubset(keys)


def test_client_onboarding_quickstart_and_audit_verification_render_in_french():
    def render_onboarding():
        from httpx import Response

        from src.ui.client_onboarding import render_client_onboarding

        dataset_id = "prod_catalog.finance.gl_transactions"
        policy = {"dataset_id": dataset_id, "approval_status": "approved", "allowed_columns": ["amount", "currency"],
                  "allowed_entra_groups": ["finance_analysts"], "updated_at": "current-revision"}
        draft = {"id": "draft-a", "dataset_id": dataset_id, "client_name": "Finance", "identity_type": "delegated",
                 "group_id": "finance_analysts", "columns": ["amount"], "query_limit": None}

        class Client:
            def request(self, method, path, **kwargs):
                if path.endswith("/verify"):
                    assert method == "POST"
                    assert kwargs["json_body"] == {
                        "allowed_correlation_id": "allowed-event", "denied_correlation_id": "denied-event",
                    }
                    return Response(200, json={
                        "verified": True, "allowed": {"status": "verified"},
                        "denied": {"status": "verified", "stage": "dataset_access", "http_status": 403},
                    })
                if path.endswith("/client-onboarding"):
                    return Response(200, json=[draft])
                assert path.endswith("/onboarding")
                return Response(200, json={
                    "gateway_url": "https://api.example.com/table-data",
                    "consumer_openapi_url": "https://api.example.com/contract.json",
                    "entra_auth": {"delegated_scope": "api://table-data/TableData.Read"},
                })

        render_client_onboarding(Client(), env_name="development", datasets=[policy], workloads=[], locale="fr")

    app = AppTest.from_function(render_onboarding).run()
    assert not app.exception
    app.selectbox(key="client_onboarding_development_select").select("draft-a").run()
    assert not app.exception
    snippets = [item.value for item in app.get("code")]
    assert any("https://api.example.com/table-data/api/v1/tables/prod_catalog/finance/gl_transactions/query" in text
               and '${TABLE_DATA_DELEGATED_TOKEN}' in text and '{"columns":["amount"],"page_size":1}' in text
               for text in snippets)
    assert any('"rows": []' in text for text in snippets)
    app.text_input[0].set_value("allowed-event")
    app.text_input[1].set_value("denied-event")
    next(button for button in app.button if button.label == "Vérifier les deux requêtes").click().run()
    assert not app.exception
    assert any("Accès du client et refus vérifiés." == item.value for item in app.success)


def test_published_apis_preflight_button_runs_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("SNAPSHOT_DB_PATH", str(tmp_path / "pub_preflight.duckdb"))

    def _run_pub():
        from typing import Any  # noqa: F401 - AppTest executes this function as an isolated script

        import streamlit as st
        from src.ui.data_apis import render_data_apis_hub

        class _Resp:
            def __init__(self, status_code: int, payload: Any) -> None:
                self.status_code = status_code
                self._payload = payload

            def json(self) -> Any:
                return self._payload

        class _Client:
            def request(self, _method: str, path: str, **_kwargs):
                if path.endswith("/table-api/datasets"):
                    return _Resp(
                        200,
                        [
                            {
                                "dataset_id": "main.finance.grant_awards",
                                "catalog_name": "main",
                                "schema_name": "finance",
                                "table_name": "grant_awards",
                                "classification": "restricted",
                                "approval_status": "approved",
                                "allowed_columns": ["award_id"],
                            }
                        ],
                    )
                if path.endswith("/preflight"):
                    return _Resp(
                        200,
                        {
                            "downstream_result": {
                                "dataset_id": "main.finance.grant_awards",
                                "overall_status": "pass",
                                "ready_to_serve": True,
                                "checks": [{"name": "policy_approval", "status": "pass", "detail": "Approved"}],
                            }
                        },
                    )
                return _Resp(200, [])

        st.session_state["data_apis_subtab"] = "published"
        render_data_apis_hub(
            _Client(),  # type: ignore[arg-type]
            env_name="development",
            env_label="Development",
            can_approve_access=True,
            can_operate=True,
            primary_role="access_approver",
            locale="en",
        )

    at = AppTest.from_function(_run_pub).run()
    assert not at.exception
    pre_btn = next(b for b in at.button if b.key == "data_apis_btn_preflight")
    pre_btn.click()
    at2 = at.run()
    assert not at2.exception
    html_text = " ".join(getattr(el, "body", "") or getattr(el, "value", "") for el in at2.get("html"))
    assert "Preflight PASSED" in html_text


def test_deeplink_api_monitor_routes_into_data_apis_and_access_requests_separated(tmp_path, monkeypatch):
    from src.config import BASE_DIR
    from tests.test_ui_streamlit import _click_button, _setup_streamlit_env

    _setup_streamlit_env(tmp_path, monkeypatch)
    at = AppTest.from_file(str(BASE_DIR / "app.py"), default_timeout=15)
    at.run()
    assert not at.exception
    _click_button(at, "platform_persona_mock-admin")
    at.query_params["view"] = "api_monitor"
    at.query_params["env"] = "development"
    at.run()
    assert not at.exception
    assert at.session_state["ac_tab"] == "data_apis"
    assert at.session_state["data_apis_subtab"] == "monitoring"

    # Switch to 05 Access Requests and verify Portal Access Requests panel loads without Publish Wizard controls
    at.query_params.clear()
    req_btn = next(b for b in at.button if b.key == "platform_nav_access_requests")
    req_btn.click()
    at.run()
    assert not at.exception
    assert at.session_state["ac_tab"] == "access_requests"
    assert not any(b.key == "data_apis_wizard_toggle" for b in at.button)
