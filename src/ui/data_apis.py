"""Unified 02 Data APIs hub: Published APIs, Consumers & Quotas, Cache & Monitoring, Gateway."""
from __future__ import annotations

import uuid
from typing import Any

import streamlit as st
from platform_ui.chrome import render_confirmation_modal
from platform_ui.components import render_editorial_table, render_kpi_strip, render_notice_strip, render_section_header

from src.ui.api_monitor import render_api_monitor
from src.ui.cache_advisor import render_preflight_summary
from src.ui.client import ConsoleBackendClient, translate
from src.ui.data_apis_sandbox import (
    render_curation_controls,
    render_handoff_card,
    render_try_query_sandbox,
)
from src.ui.data_apis_wizard import render_publish_wizard

_SUBTABS = ("published", "consumers", "monitoring", "gateway")
_STATUS_BADGES = {"approved": "granted", "pending": "accent", "revoked": "restricted"}


def _extract_error(resp) -> str:
    try:
        data = resp.json()
        return str(data.get("detail") or data)
    except Exception:
        return f"HTTP {resp.status_code}"


def _sync_workload_bindings(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    dataset_id: str,
    workload_ids: list[str],
) -> None:
    if not workload_ids:
        return
    wl_resp = client.request("GET", "/api/v1/console/table-api/workloads", params={"env": env_name})
    if wl_resp.status_code != 200:
        return
    by_id = {str(w.get("workload_id")): w for w in wl_resp.json() if w.get("workload_id")}
    for wid in workload_ids:
        wl = by_id.get(wid)
        if not wl:
            continue
        allowed = list(wl.get("allowed_datasets") or [])
        if dataset_id not in allowed and "*" not in allowed:
            allowed.append(dataset_id)
            client.request(
                "PUT",
                f"/api/v1/console/table-api/workloads/{wid}",
                params={"env": env_name},
                json_body={
                    "entra_app_id": wl["entra_app_id"],
                    "uc_principal": wl["uc_principal"],
                    "allowed_datasets": allowed,
                    "status": wl.get("status", "active"),
                },
                target_env=env_name,
                idempotency_key=str(uuid.uuid4()),
            )


def _handle_confirmation(client: ConsoleBackendClient, *, env_name: str, locale: str) -> None:
    pending = st.session_state.get("data_apis_pending_confirm")
    if not pending:
        return
    decision = render_confirmation_modal(
        title=translate("modal.confirm_title", locale=locale),
        message=(
            f"{translate('modal.confirm_env', locale=locale)}: {env_name} | "
            f"{translate('modal.confirm_action', locale=locale)}: {pending['label']} — "
            f"{translate('modal.confirm_warning', locale=locale)}"
        ),
        locale=locale,
        key_prefix="data_apis_confirm",
    )
    if decision == "confirm":
        st.session_state.pop("data_apis_pending_confirm", None)
        resp = client.request(
            pending["method"],
            pending["path"],
            params={"env": env_name},
            json_body=pending.get("payload"),
            target_env=env_name,
            idempotency_key=str(uuid.uuid4()),
        )
        if resp.status_code >= 400:
            st.session_state["data_apis_feedback"] = (
                "error",
                translate("governance.action_error", locale=locale, detail=_extract_error(resp)),
            )
        else:
            if pending.get("bind_workloads") and pending.get("dataset_id"):
                _sync_workload_bindings(
                    client,
                    env_name=env_name,
                    dataset_id=str(pending["dataset_id"]),
                    workload_ids=list(pending["bind_workloads"]),
                )
            if pending.get("handoff_columns") and pending.get("dataset_id"):
                st.session_state["data_apis_last_published"] = {
                    "dataset_id": str(pending["dataset_id"]),
                    "columns": list(pending["handoff_columns"]),
                }
            cid = resp.json().get("correlation_id", "")
            st.session_state["data_apis_feedback"] = (
                "success",
                translate("operations.dispatch_success", locale=locale, status="success", cid=cid),
            )
        st.rerun()
    elif decision == "cancel":
        st.session_state.pop("data_apis_pending_confirm", None)
        st.rerun()


def _load_datasets_and_workloads(client: ConsoleBackendClient, *, env_name: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    datasets: list[dict[str, Any]] = []
    workloads: list[dict[str, Any]] = []
    ds_resp = client.request("GET", "/api/v1/console/table-api/datasets", params={"env": env_name})
    if ds_resp.status_code == 200 and isinstance(ds_resp.json(), list):
        datasets = ds_resp.json()
    wl_resp = client.request("GET", "/api/v1/console/table-api/workloads", params={"env": env_name})
    if wl_resp.status_code == 200 and isinstance(wl_resp.json(), list):
        workloads = wl_resp.json()
    return datasets, workloads


def _dataset_id(ds: dict[str, Any]) -> str:
    return str(
        ds.get("dataset_id")
        or f"{ds.get('catalog_name') or ds.get('catalog', '')}.{ds.get('schema_name') or ds.get('schema', '')}.{ds.get('table_name') or ds.get('table', '')}"
    )


def _render_edit_dataset_form(ds: dict[str, Any], *, locale: str) -> None:
    ds_id = _dataset_id(ds)
    with st.container(border=True, key="data_apis_edit_card"):
        st.subheader(translate("data_apis.edit_title", locale=locale, dataset_id=ds_id), anchor=False)
        ec1, ec2, ec3 = st.columns(3)
        with ec1:
            cls_opts = ["public", "internal", "restricted", "confidential"]
            cur_cls = str(ds.get("classification") or "internal")
            classification = st.selectbox(
                translate("governance.ds_classification", locale=locale),
                cls_opts,
                index=cls_opts.index(cur_cls) if cur_cls in cls_opts else 1,
                key="edit_ds_cls",
            )
        with ec2:
            scope_opts = ["caller_private", "group_shared"]
            cur_scope = str(ds.get("cache_scope") or "caller_private")
            cache_scope = st.selectbox(
                translate("data_apis.cache_scope_label", locale=locale),
                scope_opts,
                index=scope_opts.index(cur_scope) if cur_scope in scope_opts else 0,
                key="edit_ds_scope",
            )
        with ec3:
            cache_ttl = st.number_input(
                translate("data_apis.cache_ttl_label", locale=locale),
                min_value=0,
                max_value=604800,
                value=int(ds.get("cache_ttl_seconds") if ds.get("cache_ttl_seconds") is not None else 86400),
                key="edit_ds_ttl",
            )
        eb1, eb2 = st.columns(2)
        with eb1:
            warmup_enabled = st.checkbox(
                translate("data_apis.warmup_enabled_label", locale=locale),
                value=bool(ds.get("warmup_enabled", False)),
                key="edit_ds_warmup",
            )
        with eb2:
            export_enabled = st.checkbox(
                translate("governance.ds_export_enabled", locale=locale),
                value=bool(ds.get("export_enabled", False)),
                key="edit_ds_export",
            )
        curation_payload = render_curation_controls(
            list(ds.get("allowed_columns") or []),
            existing=ds,
            key_prefix="edit_ds_cur",
            locale=locale,
        )
        if st.button(translate("data_apis.save_changes", locale=locale), type="primary", key="edit_ds_save_btn"):
            st.session_state["data_apis_pending_confirm"] = {
                "label": f"{translate('data_apis.save_changes', locale=locale)} ({ds_id})",
                "method": "PUT",
                "path": f"/api/v1/console/table-api/datasets/{ds_id}",
                "payload": {
                    "classification": classification,
                    "cache_enabled": int(cache_ttl) > 0,
                    "cache_ttl_seconds": int(cache_ttl),
                    "cache_scope": cache_scope,
                    "warmup_enabled": bool(warmup_enabled),
                    "export_enabled": bool(export_enabled),
                    **curation_payload,
                },
            }
            st.rerun()


def _filter_datasets(datasets: list[dict[str, Any]], *, query: str, status_filter: str) -> list[dict[str, Any]]:
    filtered = []
    for ds in datasets:
        ds_id = _dataset_id(ds)
        approval = str(ds.get("approval_status") or ds.get("status") or "pending")
        steward = str(ds.get("steward_email") or "")
        if status_filter != "all" and approval != status_filter:
            continue
        if query and query not in ds_id.lower() and query not in steward.lower():
            continue
        filtered.append(ds)
    return filtered


def _render_published_tab(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    datasets: list[dict[str, Any]],
    workloads: list[dict[str, Any]],
    can_approve: bool,
    docs_url: str | None,
    locale: str,
) -> None:
    approved_cnt = sum(1 for d in datasets if (d.get("approval_status") or d.get("status")) == "approved")
    pending_cnt = sum(1 for d in datasets if (d.get("approval_status") or d.get("status")) == "pending")
    revoked_cnt = sum(1 for d in datasets if (d.get("approval_status") or d.get("status")) == "revoked")
    cached_cnt = sum(1 for d in datasets if d.get("cache_enabled", True) and int(d.get("cache_ttl_seconds") or 86400) > 0)
    render_kpi_strip([
        {"eyebrow": translate("data_apis.kpi_approved", locale=locale), "value": str(approved_cnt)},
        {"eyebrow": translate("data_apis.kpi_pending", locale=locale), "value": str(pending_cnt)},
        {"eyebrow": translate("data_apis.kpi_revoked", locale=locale), "value": str(revoked_cnt)},
        {"eyebrow": translate("data_apis.kpi_cached", locale=locale), "value": str(cached_cnt)},
    ])

    bar1, bar2, bar3 = st.columns([4, 2, 2], vertical_alignment="bottom")
    query = bar1.text_input(
        translate("data_apis.search_placeholder", locale=locale),
        key="data_apis_ds_search",
    ).strip().lower()
    status_filter = bar2.selectbox(
        translate("data_apis.status_filter", locale=locale),
        options=["all", "approved", "pending", "revoked"],
        format_func=lambda s: translate(
            "data_apis.filter_all" if s == "all" else f"data_apis.status_{s}", locale=locale
        ),
        key="data_apis_ds_status_filter",
    )
    if can_approve:
        showing = bool(st.session_state.get("data_apis_show_wizard"))
        label_key = "data_apis.close_wizard" if showing else "data_apis.publish_toggle"
        if bar3.button(translate(label_key, locale=locale), type="primary" if not showing else "secondary", key="data_apis_wizard_toggle"):
            st.session_state["data_apis_show_wizard"] = not showing
            st.rerun()

    if can_approve and st.session_state.get("data_apis_show_wizard"):
        render_publish_wizard(client, env_name=env_name, workloads=workloads, datasets=datasets, docs_url=docs_url, locale=locale)

    filtered = _filter_datasets(datasets, query=query, status_filter=status_filter)
    if not filtered:
        render_notice_strip(translate("governance.no_datasets", locale=locale), icon="table")
        return

    _render_published_table(filtered, locale=locale)

    ids = [_dataset_id(d) for d in filtered]
    selected_id = st.selectbox(translate("data_apis.select_dataset", locale=locale), options=ids, key="data_apis_selected_ds")
    selected_ds = next(d for d in filtered if _dataset_id(d) == selected_id)
    _render_published_actions(
        client,
        env_name=env_name,
        selected_id=selected_id,
        selected_ds=selected_ds,
        can_approve=can_approve,
        docs_url=docs_url,
        locale=locale,
    )


def _render_published_table(filtered: list[dict[str, Any]], *, locale: str) -> None:
    rows = []
    for ds in filtered:
        ds_id = _dataset_id(ds)
        approval = str(ds.get("approval_status") or ds.get("status") or "pending")
        groups = list(ds.get("allowed_entra_groups") or [])
        mode = str(ds.get("permission_mode") or "catalog_sync")
        entra_key = "data_apis.entra_subset_badge" if mode == "catalog_subset" else "data_apis.entra_sync_badge"
        ttl = int(ds.get("cache_ttl_seconds") if ds.get("cache_ttl_seconds") is not None else 86400)
        scope = str(ds.get("cache_scope") or "caller_private")
        rows.append([
            {"text": ds_id, "mono": True, "subtext": str(ds.get("classification") or "internal")},
            {"badge": (translate(entra_key, locale=locale, count=len(groups)), "info" if groups else "restricted")},
            {"text": f"{scope} · {ttl}s", "mono": True},
            {"badge": (translate(f"data_apis.status_{approval}", locale=locale), _STATUS_BADGES.get(approval, "default"))},
            str(ds.get("steward_email") or translate("common.none", locale=locale)),
        ])

    render_editorial_table(
        [
            translate("data_apis.col_dataset", locale=locale),
            translate("data_apis.col_entra", locale=locale),
            translate("data_apis.col_cache", locale=locale),
            translate("data_apis.col_status", locale=locale),
            translate("data_apis.col_steward", locale=locale),
        ],
        rows,
        caption=translate("governance.datasets_title", locale=locale),
    )


def _render_secondary_actions(cols: list[Any], selected_id: str, *, locale: str) -> None:
    if cols[0].button(translate("data_apis.btn_snippets", locale=locale), key="data_apis_btn_snippets"):
        st.session_state["data_apis_snippet_ds"] = None if st.session_state.get("data_apis_snippet_ds") == selected_id else selected_id
        st.rerun()
    if cols[1].button(translate("data_apis.btn_preflight", locale=locale), key="data_apis_btn_preflight"):
        st.session_state["data_apis_preflight_ds"] = selected_id
    if cols[2].button(translate("data_apis.btn_try_query", locale=locale), key="data_apis_btn_try_query"):
        st.session_state["data_apis_try_ds"] = None if st.session_state.get("data_apis_try_ds") == selected_id else selected_id
        st.rerun()
    if cols[3].button(translate("data_apis.btn_audit", locale=locale), key="data_apis_btn_audit"):
        st.session_state["audit_prefill"] = {"service": "table_data_api"}
        st.session_state["ac_tab"] = "audit"
        st.rerun()


def _render_published_actions(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    selected_id: str,
    selected_ds: dict[str, Any],
    can_approve: bool,
    docs_url: str | None,
    locale: str,
) -> None:
    approval = str(selected_ds.get("approval_status") or selected_ds.get("status") or "pending")
    primary_cols = st.columns(4)
    with primary_cols[0]:
        if approval != "approved" and st.button(translate("data_apis.btn_approve", locale=locale), disabled=not can_approve, key="data_apis_btn_approve"):
            st.session_state["data_apis_pending_confirm"] = {
                "label": f"{translate('data_apis.btn_approve', locale=locale)} ({selected_id})",
                "method": "PUT",
                "path": f"/api/v1/console/table-api/datasets/{selected_id}",
                "payload": {"approval_status": "approved"},
            }
            st.rerun()
        elif approval == "approved" and st.button(translate("data_apis.btn_revoke", locale=locale), disabled=not can_approve, key="data_apis_btn_revoke"):
            st.session_state["data_apis_pending_confirm"] = {
                "label": f"{translate('data_apis.btn_revoke', locale=locale)} ({selected_id})",
                "method": "PUT",
                "path": f"/api/v1/console/table-api/datasets/{selected_id}",
                "payload": {"approval_status": "revoked"},
            }
            st.rerun()
    if primary_cols[1].button(translate("data_apis.btn_edit", locale=locale), disabled=not can_approve, key="data_apis_btn_edit"):
        st.session_state["data_apis_editing_ds"] = None if st.session_state.get("data_apis_editing_ds") == selected_id else selected_id
        st.rerun()
    if primary_cols[2].button(translate("data_apis.btn_warm", locale=locale), disabled=not can_approve, key="data_apis_btn_warm"):
        st.session_state["data_apis_pending_confirm"] = {
            "label": f"{translate('data_apis.btn_warm', locale=locale)} ({selected_id})",
            "method": "POST",
            "path": f"/api/v1/console/table-api/datasets/{selected_id}/cache/warm",
            "payload": {"trigger": "manual"},
        }
        st.rerun()
    if primary_cols[3].button(translate("data_apis.btn_purge", locale=locale), disabled=not can_approve, key="data_apis_btn_purge"):
        st.session_state["data_apis_pending_confirm"] = {
            "label": f"{translate('data_apis.btn_purge', locale=locale)} ({selected_id})",
            "method": "POST",
            "path": f"/api/v1/console/table-api/datasets/{selected_id}/cache/invalidate",
            "payload": None,
        }
        st.rerun()
    secondary_cols = st.columns(4)
    _render_secondary_actions(secondary_cols, selected_id, locale=locale)

    if st.session_state.get("data_apis_preflight_ds") == selected_id:
        render_preflight_summary(client, env_name=env_name, dataset_id=selected_id, locale=locale)

    if can_approve and st.session_state.get("data_apis_editing_ds") == selected_id:
        _render_edit_dataset_form(selected_ds, locale=locale)
    if st.session_state.get("data_apis_snippet_ds") == selected_id:
        render_handoff_card(
            selected_id,
            columns=list(selected_ds.get("allowed_columns") or []),
            docs_url=docs_url,
            locale=locale,
        )
    if st.session_state.get("data_apis_try_ds") == selected_id:
        render_try_query_sandbox(
            client,
            env_name=env_name,
            dataset_id=selected_id,
            columns=list(selected_ds.get("allowed_columns") or []),
            locale=locale,
            key_prefix="pub_try",
        )


def _render_consumers_tab(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    datasets: list[dict[str, Any]],
    workloads: list[dict[str, Any]],
    can_approve: bool,
    locale: str,
) -> None:
    render_section_header(translate("governance.workloads_title", locale=locale), level=3)
    dataset_ids = [_dataset_id(d) for d in datasets]
    if workloads:
        render_editorial_table(
            ["Workload ID", translate("governance.wl_app_id", locale=locale), translate("governance.wl_principal", locale=locale), translate("data_apis.col_status", locale=locale), translate("governance.wl_datasets", locale=locale)],
            [
                [
                    {"text": str(w.get("workload_id") or ""), "mono": True},
                    {"text": str(w.get("entra_app_id") or ""), "mono": True},
                    {"text": str(w.get("uc_principal") or ""), "mono": True},
                    {"badge": (
                        translate(f"data_apis.workload_status_{w.get('status', 'active')}", locale=locale),
                        "granted" if w.get("status", "active") == "active" else "restricted",
                    )},
                    ", ".join(w.get("allowed_datasets") or []) or translate("common.none", locale=locale),
                ]
                for w in workloads
            ],
            caption=translate("governance.workloads_title", locale=locale),
        )
        wl_ids = [str(w["workload_id"]) for w in workloads if w.get("workload_id")]
        sel_wid = st.selectbox("Workload", options=wl_ids, key="data_apis_sel_wl")
        sel_wl = next(w for w in workloads if w.get("workload_id") == sel_wid)
        wc1, wc2 = st.columns(2)
        with wc1:
            is_active = sel_wl.get("status", "active") == "active"
            toggle_key = "data_apis.workload_suspend" if is_active else "data_apis.workload_reactivate"
            next_status = "revoked" if is_active else "active"
            if st.button(translate(toggle_key, locale=locale), disabled=not can_approve, key="data_apis_wl_toggle_btn"):
                st.session_state["data_apis_pending_confirm"] = {
                    "label": f"{translate(toggle_key, locale=locale)} ({sel_wid})",
                    "method": "PUT",
                    "path": f"/api/v1/console/table-api/workloads/{sel_wid}",
                    "payload": {
                        "entra_app_id": sel_wl["entra_app_id"],
                        "uc_principal": sel_wl["uc_principal"],
                        "allowed_datasets": list(sel_wl.get("allowed_datasets") or []),
                        "status": next_status,
                    },
                }
                st.rerun()
        with wc2:
            if st.button(translate("data_apis.workload_delete", locale=locale), disabled=not can_approve, key="data_apis_wl_delete_btn"):
                st.session_state["data_apis_pending_confirm"] = {
                    "label": f"{translate('data_apis.workload_delete', locale=locale)} ({sel_wid})",
                    "method": "DELETE",
                    "path": f"/api/v1/console/table-api/workloads/{sel_wid}",
                    "payload": None,
                }
                st.rerun()
    else:
        render_notice_strip(translate("governance.no_workloads", locale=locale), icon="shield")

    with st.container(border=True, key="data_apis_register_wl"):
        w1, w2, w3 = st.columns(3)
        with w1:
            wl_app_id = st.text_input(translate("governance.wl_app_id", locale=locale), key="data_apis_wl_app_id")
        with w2:
            wl_principal = st.text_input(translate("governance.wl_principal", locale=locale), key="data_apis_wl_principal")
        with w3:
            wl_datasets = st.multiselect(
                translate("data_apis.bind_workloads", locale=locale),
                options=dataset_ids,
                key="data_apis_wl_datasets",
            )
        if st.button(
            translate("governance.wl_register", locale=locale),
            disabled=(not can_approve) or (not wl_app_id.strip()) or (not wl_principal.strip()),
            key="data_apis_wl_register_btn",
        ):
            st.session_state["data_apis_pending_confirm"] = {
                "label": f"{translate('governance.wl_register', locale=locale)} ({wl_app_id.strip()})",
                "method": "POST",
                "path": "/api/v1/console/table-api/workloads",
                "payload": {
                    "entra_app_id": wl_app_id.strip(),
                    "uc_principal": wl_principal.strip(),
                    "allowed_datasets": wl_datasets,
                },
            }
            st.rerun()

    st.divider()
    _render_quotas_section(client, env_name=env_name, workloads=workloads, can_approve=can_approve, locale=locale)


def _render_quotas_section(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    workloads: list[dict[str, Any]],
    can_approve: bool,
    locale: str,
) -> None:
    render_section_header(translate("governance.quotas_title", locale=locale), level=3)
    scope_opts = ["default", *[str(w["entra_app_id"]) for w in workloads if w.get("entra_app_id")]]
    selected_scope = st.selectbox(
        translate("data_apis.quota_scope_label", locale=locale),
        options=scope_opts,
        format_func=lambda s: translate("data_apis.quota_scope_default", locale=locale) if s == "default" else s,
        key="data_apis_quota_scope",
    )
    q_resp = client.request("GET", "/api/v1/console/table-api/quotas", params={"env": env_name, "scope": selected_scope})
    quotas: dict[str, Any] = q_resp.json() if q_resp.status_code == 200 and isinstance(q_resp.json(), dict) else {}
    qc1, qc2, qc3, qc4 = st.columns(4)
    with qc1:
        q_queries = st.number_input(
            translate("governance.quota_queries", locale=locale), 1, 100,
            int(quotas.get("max_concurrent_queries_per_caller") or 10), key="data_apis_q_queries",
        )
    with qc2:
        q_exports = st.number_input(
            translate("governance.quota_exports", locale=locale), 1, 50,
            int(quotas.get("max_concurrent_exports_per_caller") or 3), key="data_apis_q_exports",
        )
    with qc3:
        q_warehouse = st.number_input(
            translate("governance.quota_warehouse", locale=locale), 1, 500,
            int(quotas.get("warehouse_max_concurrency") or 20), key="data_apis_q_warehouse",
        )
    with qc4:
        q_timeout = st.number_input(
            translate("governance.quota_timeout", locale=locale), 1, 300,
            int(quotas.get("default_query_timeout_seconds") or 30), key="data_apis_q_timeout",
        )
    if st.button(translate("governance.quotas_save", locale=locale), disabled=not can_approve, key="data_apis_quotas_save_btn"):
        st.session_state["data_apis_pending_confirm"] = {
            "label": f"{translate('governance.quotas_save', locale=locale)} ({selected_scope})",
            "method": "PUT",
            "path": "/api/v1/console/table-api/quotas",
            "payload": {
                "scope": selected_scope,
                "max_concurrent_queries_per_caller": int(q_queries),
                "max_concurrent_exports_per_caller": int(q_exports),
                "warehouse_max_concurrency": int(q_warehouse),
                "default_query_timeout_seconds": int(q_timeout),
            },
        }
        st.rerun()


def _render_gateway_tab(client: ConsoleBackendClient, *, env_name: str, docs_url: str | None, locale: str) -> None:
    render_section_header(translate("governance.onboarding_title", locale=locale), level=3)
    ob_resp = client.request("GET", "/api/v1/console/table-api/onboarding", params={"env": env_name})
    if ob_resp.status_code == 200 and isinstance(ob_resp.json(), dict):
        ob = ob_resp.json()
        entra_auth = ob.get("entra_auth") if isinstance(ob.get("entra_auth"), dict) else {}
        delegated_scope = ob.get("delegated_scope") or entra_auth.get("delegated_scope") or "TableData.Read"
        workload_role = ob.get("workload_role") or entra_auth.get("workload_app_role") or "TableData.Workload.Read"
        resolved_docs = ob.get("docs_url") or docs_url or ob.get("swagger_ui_url")
        oc1, oc2, oc3 = st.columns(3)
        oc1.caption(f"{translate('governance.delegated_scope', locale=locale)}: {delegated_scope}")
        oc2.caption(f"{translate('governance.workload_role', locale=locale)}: {workload_role}")
        if resolved_docs and str(resolved_docs).startswith(("http://", "https://")):
            with oc3:
                st.link_button(translate("governance.open_swagger", locale=locale), str(resolved_docs))
    render_section_header(translate("data_apis.apim_checklist_title", locale=locale), level=3)
    render_notice_strip(translate("data_apis.apim_contract_note", locale=locale), icon="shield")


def render_data_apis_hub(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    env_label: str,
    can_approve_access: bool,
    can_operate: bool,
    primary_role: str,
    docs_url: str | None = None,
    auto_refresh: bool = False,
    locale: str = "en",
) -> None:
    """Render unified 02 Data APIs hub across Published APIs, Consumers, Monitoring, and Gateway."""
    st.caption(translate("data_apis.subtitle", locale=locale, env=env_label))

    feedback = st.session_state.pop("data_apis_feedback", None)
    if feedback:
        kind, msg = feedback
        if kind == "success":
            st.success(msg)
        else:
            st.error(msg)

    _handle_confirmation(client, env_name=env_name, locale=locale)

    if "data_apis_subtab_override" in st.session_state:
        override = str(st.session_state.pop("data_apis_subtab_override") or "published")
        if override in _SUBTABS:
            st.session_state["data_apis_subtab"] = override

    current_sub = str(st.session_state.get("data_apis_subtab") or "published")
    if current_sub not in _SUBTABS:
        current_sub = "published"

    sub_cols = st.columns(len(_SUBTABS))
    for col, key in zip(sub_cols, _SUBTABS):
        with col:
            if st.button(
                translate(f"data_apis.tab_{key}", locale=locale),
                key=f"data_apis_subtab_{key}",
                type="primary" if key == current_sub else "secondary",
                use_container_width=True,
            ):
                st.session_state["data_apis_subtab"] = key
                st.rerun()

    if current_sub in ("published", "consumers"):
        datasets, workloads = _load_datasets_and_workloads(client, env_name=env_name)
    else:
        datasets, workloads = [], []
    if current_sub == "published":
        if not can_approve_access:
            st.info(translate("governance.read_only_notice", locale=locale, role=translate(f"roles.{primary_role}", locale=locale)))
        _render_published_tab(
            client, env_name=env_name, datasets=datasets, workloads=workloads,
            can_approve=can_approve_access, docs_url=docs_url, locale=locale,
        )
    elif current_sub == "consumers":
        if not can_approve_access:
            st.info(translate("governance.read_only_notice", locale=locale, role=translate(f"roles.{primary_role}", locale=locale)))
        _render_consumers_tab(
            client, env_name=env_name, datasets=datasets, workloads=workloads,
            can_approve=can_approve_access, locale=locale,
        )
    elif current_sub == "monitoring":
        render_api_monitor(
            client,
            env_name=env_name,
            env_label=env_label,
            locale=locale,
            auto_refresh=auto_refresh,
            can_operate=can_operate or can_approve_access,
        )
    else:
        _render_gateway_tab(client, env_name=env_name, docs_url=docs_url, locale=locale)
