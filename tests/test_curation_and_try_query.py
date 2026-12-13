"""Phase 4 tests for Admin Console curation controls, Try Query sandbox, drift/DQ advisor, and EN/FR parity."""
from __future__ import annotations

import json
from pathlib import Path

from src.models import DatasetPolicyPatchPayload, DatasetPolicyPayload
from src.ui.api_monitor import _ALERT_CODES
from src.ui.cache_advisor import _evaluate_recommendations
from src.ui.data_apis_wizard import build_handoff_snippets

_ROOT = Path(__file__).resolve().parent.parent


def test_try_query_bff_auth_validation_and_limit_five(console_env):
    client, _sim = console_env
    approver_hdrs = {"Authorization": "Bearer mock-access-approver"}
    viewer_hdrs = {"Authorization": "Bearer mock-ops-viewer"}

    # Role guard: operations_viewer denied (403)
    assert (
        client.post(
            "/api/v1/console/table-api/datasets/main.finance.grant_awards/try-query?env=development",
            json={"page_size": 3},
            headers=viewer_hdrs,
        ).status_code
        == 403
    )

    # Bad dataset_id -> 400
    assert (
        client.post(
            "/api/v1/console/table-api/datasets/invalid_dataset/try-query?env=development",
            json={"page_size": 3},
            headers=approver_hdrs,
        ).status_code
        == 400
    )

    # Page size > 5 -> 422
    assert (
        client.post(
            "/api/v1/console/table-api/datasets/main.finance.grant_awards/try-query?env=development",
            json={"page_size": 10},
            headers=approver_hdrs,
        ).status_code
        == 422
    )

    # Happy path
    res = client.post(
        "/api/v1/console/table-api/datasets/main.finance.grant_awards/try-query?env=development",
        json={"columns": ["award_id", "amount", "email"], "page_size": 4},
        headers=approver_hdrs,
    )
    assert res.status_code == 200
    body = res.json()
    assert len(body["rows"]) == 4
    assert body["x_cache"] == "HIT"
    assert body["etag"].startswith('W/"main.finance.grant_awards:')
    assert body["x_data_freshness"] == "2026-12-01T06:00:00Z"
    assert body["masked_columns"] == ["email"]
    assert body["applied_row_filters"] == {"region": ["NA"]}
    assert isinstance(body["latency_ms"], int)
    assert _sim.call_counts.get("table_admin_try_query") == 1

    # Console audit trail records table_api.dataset_try_query
    from src.store import get_store

    events = get_store().list_audit_events(limit=20)
    assert any(
        ev["action"] == "table_api.dataset_try_query"
        and ev["resource"] == "table_api:dataset:main.finance.grant_awards"
        and ev["outcome"] == "success"
        for ev in events
    )


def test_wizard_step2_receives_step1_chosen_cols(monkeypatch):
    from src.ui import data_apis_wizard as wiz

    captured: dict[str, object] = {}
    monkeypatch.setattr(wiz, "render_curation_controls", lambda cols, **kw: captured.update({"cols": list(cols)}) or {
        "query_mode": "flexible",
        "primary_key_column": None,
        "allow_pk_lookup": False,
        "sortable_columns": [],
        "allow_sorting": True,
        "allow_aggregates": False,
        "require_dq_pass": False,
        "deprecation_status": "active",
        "sunset_at": None,
        "forced_filters": [],
        "curated_presets": [],
    })
    monkeypatch.setattr(wiz.st, "divider", lambda: None)
    monkeypatch.setattr(wiz.st, "markdown", lambda *a, **kw: None)

    class _DummyCol:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def text_input(self, *a, **kw):
            return ""

    monkeypatch.setattr(wiz.st, "columns", lambda n: [_DummyCol() for _ in range(n)])
    monkeypatch.setattr(wiz.st, "selectbox", lambda label, options, **kw: options[0])
    monkeypatch.setattr(wiz.st, "multiselect", lambda label, options, default=None, **kw: list(default or []))
    monkeypatch.setattr(wiz.st, "number_input", lambda label, value=0, **kw: value)
    monkeypatch.setattr(wiz.st, "checkbox", lambda label, value=False, **kw: value)

    wiz._render_wizard_step2(
        chosen_cols=["transaction_id", "amount"],
        select_groups=["finance_group"],
        detail={"columns": [{"column_name": "transaction_id"}, {"column_name": "amount"}, {"column_name": "ssn"}]},
        locale="en",
    )
    assert captured["cols"] == ["transaction_id", "amount"]


def test_curation_payload_models_and_handoff_snippets():
    full = DatasetPolicyPayload(
        catalog="prod_catalog",
        schema="finance",
        table="gl_transactions",
        allowed_columns=["transaction_id", "amount"],
        query_mode="curated_presets_only",
        curated_presets=[{"name": "top_txns", "columns": ["transaction_id", "amount"], "page_size": 25}],
        forced_filters=[{"column": "region", "op": "eq", "value": "NA"}],
        primary_key_column="transaction_id",
        sortable_columns=["amount"],
        allow_sorting=True,
        allow_pk_lookup=True,
        allow_aggregates=True,
        require_dq_pass=True,
        deprecation_status="deprecated",
        sunset_at="2027-01-01T00:00:00Z",
    )
    dumped = full.model_dump(by_alias=True)
    assert dumped["query_mode"] == "curated_presets_only"
    assert dumped["primary_key_column"] == "transaction_id"
    assert dumped["require_dq_pass"] is True

    patch = DatasetPolicyPatchPayload(query_mode="flexible", allow_aggregates=False, require_dq_pass=True)
    assert patch.model_dump(exclude_none=True) == {
        "query_mode": "flexible",
        "allow_aggregates": False,
        "require_dq_pass": True,
    }

    snippets = build_handoff_snippets("prod_catalog.finance.gl_transactions", columns=["transaction_id", "amount"])
    assert snippets["schema_endpoint"].endswith("/prod_catalog/finance/gl_transactions/schema")
    assert snippets["aggregate_endpoint"].endswith("/prod_catalog/finance/gl_transactions/aggregate")
    assert "/query" in snippets["endpoint"]


def test_advisor_drift_and_dq_held_findings_alerts_and_locale_parity():
    class _DummyClient:
        def request(self, *_args, **_kwargs):
            class _Resp:
                status_code = 200

                def json(self):
                    return []

            return _Resp()

    ds_id = "prod_catalog.research.clinical_trials"
    findings, _unpinned, _drifted = _evaluate_recommendations(
        _DummyClient(),
        env_name="development",
        metrics={
            "schema_drift_datasets": {ds_id: {"missing_columns": ["legacy_col"]}},
            "dataset_cache_metrics": [
                {"dataset_id": ds_id, "warmup_status": "held_dq_failed", "dq_status": "FAIL", "requests": 0}
            ],
        },
        datasets=[{"dataset_id": ds_id, "allowed_columns": ["trial_id"], "allowed_entra_groups": []}],
        locale="en",
    )
    texts = [f["finding"] for f in findings]
    assert any("legacy_col" in item for item in texts)
    assert any("FAIL" in item for item in texts)
    assert "warmup_overdue" in _ALERT_CODES
    assert "schema_drift_detected" in _ALERT_CODES

    en = json.loads((_ROOT / "locale" / "en.json").read_text(encoding="utf-8"))
    fr = json.loads((_ROOT / "locale" / "fr.json").read_text(encoding="utf-8"))
    for section, mapping in en.items():
        if isinstance(mapping, dict):
            assert set(mapping.keys()) == set(fr[section].keys())
