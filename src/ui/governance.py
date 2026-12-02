"""Access & API Governance panel: Portal access requests + Table API policies/workloads/quotas."""
from __future__ import annotations

import uuid
from typing import Any

import streamlit as st
from platform_ui.chrome import render_confirmation_modal

from src.ui.client import ConsoleBackendClient, translate


def _extract_error(resp) -> str:
    try:
        data = resp.json()
        return str(data.get("detail") or data)
    except Exception:
        return f"HTTP {resp.status_code}"


def render_governance_panel(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    can_approve_access: bool,
    primary_role: str,
    locale: str = "en",
) -> None:
    """Render Access & API Governance panel."""
    st.subheader(translate("governance.title", locale=locale))
    st.caption(translate("governance.subtitle", locale=locale))

    feedback = st.session_state.pop("gov_feedback", None)
    if feedback:
        kind, msg = feedback
        if kind == "success":
            st.success(msg)
        else:
            st.error(msg)

    # Developer onboarding section (available to operations_viewer+)
    st.markdown(f"#### {translate('governance.onboarding_title', locale=locale)}")
    ob_resp = client.request("GET", "/api/v1/console/table-api/onboarding", params={"env": env_name})
    if ob_resp.status_code == 200:
        ob = ob_resp.json()
        oc1, oc2, oc3 = st.columns(3)
        oc1.caption(f"{translate('governance.delegated_scope', locale=locale)}: {ob.get('delegated_scope', 'TableData.Read')}")
        oc2.caption(f"{translate('governance.workload_role', locale=locale)}: {ob.get('workload_role', 'TableData.Workload.Read')}")
        if ob.get("docs_url"):
            with oc3:
                st.link_button(
                    translate("governance.open_swagger", locale=locale),
                    str(ob["docs_url"]),
                )

    if not can_approve_access:
        st.info(
            translate(
                "governance.read_only_notice",
                locale=locale,
                role=translate(f"roles.{primary_role}", locale=locale),
            )
        )
        return

    pending = st.session_state.get("gov_pending_confirm")
    if pending:
        decision = render_confirmation_modal(
            title=translate("modal.confirm_title", locale=locale),
            message=(
                f"{translate('modal.confirm_env', locale=locale)}: {env_name} | "
                f"{translate('modal.confirm_action', locale=locale)}: {pending['label']} — "
                f"{translate('modal.confirm_warning', locale=locale)}"
            ),
            locale=locale,
            key_prefix="gov_confirm",
        )
        if decision == "confirm":
            st.session_state.pop("gov_pending_confirm", None)
            resp = client.request(
                pending["method"],
                pending["path"],
                params={"env": env_name},
                json_body=pending.get("payload"),
                target_env=env_name,
                idempotency_key=str(uuid.uuid4()),
            )
            if resp.status_code >= 400:
                st.session_state["gov_feedback"] = (
                    "error",
                    translate("governance.action_error", locale=locale, detail=_extract_error(resp)),
                )
            else:
                cid = resp.json().get("correlation_id", "")
                st.session_state["gov_feedback"] = (
                    "success",
                    translate("operations.dispatch_success", locale=locale, status="success", cid=cid),
                )
            st.rerun()
        elif decision == "cancel":
            st.session_state.pop("gov_pending_confirm", None)
            st.rerun()

    st.divider()
    st.markdown(f"#### {translate('governance.requests_title', locale=locale)}")
    req_resp = client.request("GET", "/api/v1/console/access-requests", params={"env": env_name})
    if req_resp.status_code == 200:
        requests_list = req_resp.json()
        if not requests_list:
            st.caption(translate("governance.no_requests", locale=locale))
        else:
            for item in requests_list:
                rid = str(item.get("request_id") or "")
                rc1, rc2, rc3, rc4 = st.columns([3, 3, 2, 3])
                rc1.text(str(item.get("requester_email") or ""))
                rc2.text(str(item.get("workspace_name") or item.get("resource") or ""))
                rc3.text(str(item.get("status") or ""))
                with rc4:
                    b_app, b_den = st.columns(2)
                    with b_app:
                        if st.button(
                            translate("governance.approve_btn", locale=locale),
                            key=f"gov_approve_{rid}",
                        ):
                            st.session_state["gov_pending_confirm"] = {
                                "label": f"{translate('governance.approve_btn', locale=locale)} ({rid})",
                                "method": "PUT",
                                "path": f"/api/v1/console/access-requests/{rid}",
                                "payload": {"status": "approved"},
                            }
                            st.rerun()
                    with b_den:
                        if st.button(
                            translate("governance.deny_btn", locale=locale),
                            key=f"gov_deny_{rid}",
                        ):
                            st.session_state["gov_pending_confirm"] = {
                                "label": f"{translate('governance.deny_btn', locale=locale)} ({rid})",
                                "method": "PUT",
                                "path": f"/api/v1/console/access-requests/{rid}",
                                "payload": {"status": "denied"},
                            }
                            st.rerun()

    st.divider()
    st.markdown(f"#### {translate('governance.datasets_title', locale=locale)}")
    ds_resp = client.request("GET", "/api/v1/console/table-api/datasets", params={"env": env_name})
    if ds_resp.status_code == 200:
        datasets = ds_resp.json()
        if not datasets:
            st.caption(translate("governance.no_datasets", locale=locale))
        else:
            for ds in datasets:
                st.text(
                    f"{ds.get('catalog')}.{ds.get('schema')}.{ds.get('table')} "
                    f"[{ds.get('classification', 'internal')}] ({ds.get('status', 'approved')})"
                )

    dc1, dc2, dc3, dc4 = st.columns(4)
    with dc1:
        ds_catalog = st.text_input(translate("governance.ds_catalog", locale=locale), value="main", key="gov_ds_catalog")
    with dc2:
        ds_schema = st.text_input(translate("governance.ds_schema", locale=locale), value="finance", key="gov_ds_schema")
    with dc3:
        ds_table = st.text_input(translate("governance.ds_table", locale=locale), value="", key="gov_ds_table")
    with dc4:
        ds_class = st.selectbox(
            translate("governance.ds_classification", locale=locale),
            options=["public", "internal", "restricted", "confidential"],
            index=1,
            key="gov_ds_class",
        )
    ds_cols = st.text_input(translate("governance.ds_columns", locale=locale), value="id,amount", key="gov_ds_cols")
    ds_export = st.checkbox(translate("governance.ds_export_enabled", locale=locale), value=False, key="gov_ds_export")
    if st.button(translate("governance.ds_save", locale=locale), key="gov_ds_save_btn", disabled=not ds_table.strip()):
        st.session_state["gov_pending_confirm"] = {
            "label": f"{translate('governance.ds_save', locale=locale)} ({ds_catalog}.{ds_schema}.{ds_table.strip()})",
            "method": "POST",
            "path": "/api/v1/console/table-api/datasets",
            "payload": {
                "catalog": ds_catalog.strip(),
                "schema": ds_schema.strip(),
                "table": ds_table.strip(),
                "classification": ds_class,
                "allowed_columns": [c.strip() for c in ds_cols.split(",") if c.strip()],
                "export_enabled": ds_export,
            },
        }
        st.rerun()

    st.divider()
    st.markdown(f"#### {translate('governance.workloads_title', locale=locale)}")
    wl_resp = client.request("GET", "/api/v1/console/table-api/workloads", params={"env": env_name})
    if wl_resp.status_code == 200:
        workloads = wl_resp.json()
        if not workloads:
            st.caption(translate("governance.no_workloads", locale=locale))
        else:
            for wl in workloads:
                wid = str(wl.get("workload_id") or "")
                wc1, wc2, wc3 = st.columns([3, 4, 2])
                wc1.text(f"{wid}: {wl.get('entra_app_id', '')}")
                wc2.text(f"{wl.get('uc_principal', '')} ({wl.get('status', '')})")
                with wc3:
                    if st.button(translate("governance.wl_revoke", locale=locale), key=f"gov_wl_rev_{wid}"):
                        st.session_state["gov_pending_confirm"] = {
                            "label": f"{translate('governance.wl_revoke', locale=locale)} ({wid})",
                            "method": "DELETE",
                            "path": f"/api/v1/console/table-api/workloads/{wid}",
                            "payload": None,
                        }
                        st.rerun()

    w1, w2, w3 = st.columns(3)
    with w1:
        wl_app_id = st.text_input(translate("governance.wl_app_id", locale=locale), key="gov_wl_app_id")
    with w2:
        wl_principal = st.text_input(translate("governance.wl_principal", locale=locale), key="gov_wl_principal")
    with w3:
        wl_datasets = st.text_input(translate("governance.wl_datasets", locale=locale), key="gov_wl_datasets")
    if st.button(
        translate("governance.wl_register", locale=locale),
        key="gov_wl_register_btn",
        disabled=(not wl_app_id.strip()) or (not wl_principal.strip()),
    ):
        st.session_state["gov_pending_confirm"] = {
            "label": f"{translate('governance.wl_register', locale=locale)} ({wl_app_id.strip()})",
            "method": "POST",
            "path": "/api/v1/console/table-api/workloads",
            "payload": {
                "entra_app_id": wl_app_id.strip(),
                "uc_principal": wl_principal.strip(),
                "allowed_datasets": [d.strip() for d in wl_datasets.split(",") if d.strip()],
            },
        }
        st.rerun()

    st.divider()
    st.markdown(f"#### {translate('governance.quotas_title', locale=locale)}")
    q_resp = client.request("GET", "/api/v1/console/table-api/quotas", params={"env": env_name})
    quotas: dict[str, Any] = q_resp.json() if q_resp.status_code == 200 else {}
    qc1, qc2, qc3, qc4 = st.columns(4)
    with qc1:
        q_queries = st.number_input(
            translate("governance.quota_queries", locale=locale),
            min_value=1,
            max_value=100,
            value=int(quotas.get("max_concurrent_queries_per_caller") or 10),
            key="gov_q_queries",
        )
    with qc2:
        q_exports = st.number_input(
            translate("governance.quota_exports", locale=locale),
            min_value=1,
            max_value=50,
            value=int(quotas.get("max_concurrent_exports_per_caller") or 3),
            key="gov_q_exports",
        )
    with qc3:
        q_warehouse = st.number_input(
            translate("governance.quota_warehouse", locale=locale),
            min_value=1,
            max_value=500,
            value=int(quotas.get("warehouse_max_concurrency") or 20),
            key="gov_q_warehouse",
        )
    with qc4:
        q_timeout = st.number_input(
            translate("governance.quota_timeout", locale=locale),
            min_value=1,
            max_value=300,
            value=int(quotas.get("default_query_timeout_seconds") or 30),
            key="gov_q_timeout",
        )
    if st.button(translate("governance.quotas_save", locale=locale), key="gov_quotas_save_btn"):
        st.session_state["gov_pending_confirm"] = {
            "label": translate("governance.quotas_save", locale=locale),
            "method": "PUT",
            "path": "/api/v1/console/table-api/quotas",
            "payload": {
                "max_concurrent_queries_per_caller": int(q_queries),
                "max_concurrent_exports_per_caller": int(q_exports),
                "warehouse_max_concurrency": int(q_warehouse),
                "default_query_timeout_seconds": int(q_timeout),
            },
        }
        st.rerun()
