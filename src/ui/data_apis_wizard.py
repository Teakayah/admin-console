"""Guided 3-step Publish Table API wizard backed by Data Dictionary catalog & Entra ID permissions."""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from typing import Any

import streamlit as st
from platform_ui.components import badge_html, render_notice_strip, render_section_header

from src.ui.client import ConsoleBackendClient, translate
from src.ui.client_onboarding import render_client_onboarding
from src.ui.data_apis_sandbox import (
    build_handoff_snippets,
    render_curation_controls,
    render_handoff_card,
    render_try_query_sandbox,
)

__all__ = [
    "build_handoff_snippets",
    "render_curation_controls",
    "render_handoff_card",
    "render_publish_wizard",
    "render_try_query_sandbox",
]

_PRESETS: dict[str, dict[str, Any]] = {
    "daily_reference": {
        "classification": "internal",
        "cache_enabled": True,
        "cache_scope": "group_shared",
        "cache_ttl_seconds": 86400,
        "warmup_enabled": True,
        "auto_warm_top_n": 5,
        "max_page_size": 250,
        "export_enabled": True,
    },
    "daily_operational": {
        "classification": "internal",
        "cache_enabled": True,
        "cache_scope": "caller_private",
        "cache_ttl_seconds": 86400,
        "warmup_enabled": False,
        "auto_warm_top_n": 0,
        "max_page_size": 100,
        "export_enabled": True,
    },
    "restricted_readonly": {
        "classification": "restricted",
        "cache_enabled": True,
        "cache_scope": "caller_private",
        "cache_ttl_seconds": 300,
        "warmup_enabled": False,
        "auto_warm_top_n": 0,
        "max_page_size": 50,
        "export_enabled": False,
    },
    "high_volume_batch": {
        "classification": "internal",
        "cache_enabled": True,
        "cache_scope": "caller_private",
        "cache_ttl_seconds": 86400,
        "warmup_enabled": False,
        "auto_warm_top_n": 0,
        "max_page_size": 500,
        "export_enabled": True,
    },
}


def _load_catalog_tables(client: ConsoleBackendClient, *, env_name: str, search: str) -> list[dict[str, Any]]:
    params: dict[str, str] = {"env": env_name}
    if search.strip():
        params["search"] = search.strip()
    resp = client.request("GET", "/api/v1/console/dictionary/tables", params=params)
    if resp.status_code != 200:
        return []
    data = resp.json()
    return data if isinstance(data, list) else []


def _load_table_permissions(
    client: ConsoleBackendClient, *, env_name: str, catalog: str, schema: str, table: str,
) -> dict[str, Any] | None:
    resp = client.request(
        "GET",
        f"/api/v1/console/dictionary/tables/{catalog}/{schema}/{table}/permissions",
        params={"env": env_name},
    )
    if resp.status_code != 200:
        return None
    data = resp.json()
    return data if isinstance(data, dict) else None


def _render_inherited_entra_summary(detail: dict[str, Any] | None, *, locale: str) -> tuple[list[str], list[str]]:
    if not detail:
        render_notice_strip(translate("data_apis.no_select_principals", locale=locale), icon="shield")
        return [], []
    select_groups = [str(g) for g in detail.get("select_principals") or []]
    browse_count = int(detail.get("browse_only_count") or 0)
    st.caption(translate("data_apis.inherited_entra_title", locale=locale))
    if select_groups:
        pills = " ".join(badge_html(escape(g), variant="granted", icon="shield") for g in select_groups)
        st.html(f'<div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px;">{pills}</div>')
    else:
        render_notice_strip(translate("data_apis.no_select_principals", locale=locale), icon="shield")
    if browse_count > 0:
        st.caption(translate("data_apis.browse_excluded_note", locale=locale, count=browse_count))

    columns_meta = detail.get("columns") or []
    all_cols = [str(c["column_name"]) for c in columns_meta if c.get("column_name")]
    pii_cols = [str(c["column_name"]) for c in columns_meta if c.get("pii_hint")]
    if pii_cols:
        st.caption(translate("data_apis.pii_columns_note", locale=locale, cols=", ".join(pii_cols)))
    default_cols = [c for c in all_cols if c not in set(pii_cols)] or all_cols
    return select_groups, default_cols if all_cols else []


def _render_wizard_step1(
    client: ConsoleBackendClient, *, env_name: str, locale: str
) -> tuple[str, str, str, list[str], list[str], dict[str, Any] | None]:
    st.markdown(f"**{translate('data_apis.step_1', locale=locale)}**")
    search = st.text_input(translate("data_apis.catalog_search", locale=locale), key="wiz_catalog_search")
    tables = _load_catalog_tables(client, env_name=env_name, search=search)
    manual_mode = st.checkbox(
        translate("data_apis.manual_entry", locale=locale),
        value=len(tables) == 0,
        key="wiz_manual_mode",
    )
    detail: dict[str, Any] | None = None
    if not manual_mode and tables:
        options = [str(t["full_name"]) for t in tables]
        selected_fn = st.selectbox(translate("data_apis.pick_table", locale=locale), options, key="wiz_pick_table")
        cat, sch, tbl = selected_fn.split(".", 2)
        detail = _load_table_permissions(client, env_name=env_name, catalog=cat, schema=sch, table=tbl)
    else:
        mc1, mc2, mc3 = st.columns(3)
        with mc1:
            cat = st.text_input(translate("governance.ds_catalog", locale=locale), value="prod_catalog", key="wiz_cat").strip()
        with mc2:
            sch = st.text_input(translate("governance.ds_schema", locale=locale), value="finance", key="wiz_sch").strip()
        with mc3:
            tbl = st.text_input(translate("governance.ds_table", locale=locale), value="", key="wiz_tbl").strip()

    select_groups, default_cols = _render_inherited_entra_summary(detail, locale=locale)
    if detail and detail.get("columns"):
        all_col_names = [str(c["column_name"]) for c in detail["columns"]]
        col_labels = {
            str(c["column_name"]): (
                f"{c['column_name']} ({c.get('data_type', '')}) · PII: {c['pii_hint']}"
                if c.get("pii_hint")
                else f"{c['column_name']} ({c.get('data_type', '')})"
            )
            for c in detail["columns"]
        }
        chosen_cols = st.multiselect(
            translate("data_apis.select_columns", locale=locale),
            options=all_col_names,
            default=default_cols,
            format_func=lambda col: col_labels.get(col, col),
            key="wiz_cols_select",
        )
    else:
        raw_cols = st.text_input(translate("governance.ds_columns", locale=locale), value="id,amount", key="wiz_cols_raw")
        chosen_cols = [c.strip() for c in raw_cols.split(",") if c.strip()]
    return cat, sch, tbl, chosen_cols, select_groups, detail


def _render_wizard_step2(
    *, chosen_cols: list[str], select_groups: list[str], detail: dict[str, Any] | None, locale: str
) -> dict[str, Any]:
    st.divider()
    st.markdown(f"**{translate('data_apis.step_2', locale=locale)}**")
    preset_key = st.selectbox(
        translate("data_apis.preset_label", locale=locale),
        options=list(_PRESETS),
        format_func=lambda p: translate(f"data_apis.preset_{p}", locale=locale),
        key="wiz_preset",
    )
    preset = _PRESETS[preset_key]
    entra_mode = st.selectbox(
        translate("data_apis.entra_mode_label", locale=locale),
        options=["catalog_sync", "catalog_subset"],
        format_func=lambda m: translate(
            "data_apis.entra_mode_sync" if m == "catalog_sync" else "data_apis.entra_mode_subset",
            locale=locale,
        ),
        key="wiz_entra_mode",
    )
    if entra_mode == "catalog_subset" and select_groups:
        effective_groups = st.multiselect(
            translate("data_apis.entra_subset_select", locale=locale),
            options=select_groups,
            default=select_groups,
            key="wiz_entra_subset",
        )
    elif select_groups:
        effective_groups = list(select_groups)
    else:
        raw_groups = st.text_input(translate("data_apis.entra_subset_select", locale=locale), value="", key="wiz_entra_manual")
        effective_groups = [g.strip() for g in raw_groups.split(",") if g.strip()]

    p1, p2, p3, p4 = st.columns(4)
    with p1:
        classification = st.selectbox(
            translate("governance.ds_classification", locale=locale),
            options=["public", "internal", "restricted", "confidential"],
            index=["public", "internal", "restricted", "confidential"].index(preset["classification"]),
            key="wiz_classification",
        )
    with p2:
        cache_scope = st.selectbox(
            translate("data_apis.cache_scope_label", locale=locale),
            options=["group_shared", "caller_private"],
            index=0 if preset["cache_scope"] == "group_shared" else 1,
            key="wiz_cache_scope",
        )
    with p3:
        cache_ttl = st.number_input(
            translate("data_apis.cache_ttl_label", locale=locale),
            min_value=0,
            max_value=604800,
            value=int(preset["cache_ttl_seconds"]),
            key="wiz_cache_ttl",
        )
    with p4:
        initial_status = st.selectbox(
            translate("data_apis.initial_status_label", locale=locale),
            options=["approved", "pending"],
            format_func=lambda s: translate(f"data_apis.status_{s}", locale=locale),
            key="wiz_initial_status",
        )

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        warmup_enabled = st.checkbox(
            translate("data_apis.warmup_enabled_label", locale=locale),
            value=bool(preset["warmup_enabled"]),
            key="wiz_warmup_enabled",
        )
    with c2:
        auto_warm_top_n = st.number_input(
            translate("data_apis.auto_warm_label", locale=locale),
            min_value=0,
            max_value=25,
            value=int(preset["auto_warm_top_n"]),
            key="wiz_auto_warm_n",
        )
    with c3:
        max_page_size = st.number_input(
            translate("data_apis.max_page_label", locale=locale),
            min_value=1,
            max_value=5000,
            value=int(preset["max_page_size"]),
            key="wiz_max_page",
        )
    with c4:
        export_enabled = st.checkbox(
            translate("governance.ds_export_enabled", locale=locale),
            value=bool(preset["export_enabled"]),
            key="wiz_export_enabled",
        )
    m1, m2 = st.columns(2)
    steward_email, description = (
        m1.text_input(
            translate("data_apis.steward_label", locale=locale),
            value=str((detail or {}).get("steward_email") or ""),
            key="wiz_steward",
        ),
        m2.text_input(
            translate("data_apis.description_label", locale=locale),
            value=str((detail or {}).get("description") or ""),
            key="wiz_description",
        ),
    )
    available_cols = list(chosen_cols) or [
        str(c["column_name"]) for c in (detail or {}).get("columns", []) if c.get("column_name")
    ]
    curation_payload = render_curation_controls(available_cols, key_prefix="wiz_cur", locale=locale)
    return {
        "classification": classification,
        "max_page_size": int(max_page_size),
        "export_enabled": bool(export_enabled),
        "status": initial_status,
        "approval_status": initial_status,
        "description": description.strip(),
        "steward_email": steward_email.strip(),
        "permission_mode": entra_mode,
        "allowed_entra_groups": effective_groups,
        "permissions_synced_at": datetime.now(timezone.utc).isoformat() if detail else None,
        "cache_enabled": int(cache_ttl) > 0,
        "cache_ttl_seconds": int(cache_ttl),
        "cache_scope": cache_scope,
        "warmup_enabled": bool(warmup_enabled),
        "warmup_max_pages": 2 if warmup_enabled else 1,
        "auto_warm_top_n": int(auto_warm_top_n),
        **curation_payload,
    }


def render_publish_wizard(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    workloads: list[dict[str, Any]],
    docs_url: str | None,
    locale: str,
    datasets: list[dict[str, Any]] | None = None,
) -> None:
    """Render the guided 3-step Publish Table API wizard."""
    with st.container(border=True, key="data_apis_publish_wizard"):
        render_section_header(translate("data_apis.wizard_title", locale=locale), level=3)
        render_notice_strip(translate("data_apis.wizard_instant_note", locale=locale), icon="activity")
        cat, sch, tbl, chosen_cols, select_groups, detail = _render_wizard_step1(client, env_name=env_name, locale=locale)
        step2_payload = _render_wizard_step2(
            chosen_cols=chosen_cols, select_groups=select_groups, detail=detail, locale=locale
        )

        st.divider()
        st.markdown(f"**{translate('data_apis.step_3', locale=locale)}**")
        wl_options = [str(w["workload_id"]) for w in workloads if w.get("workload_id")]
        wl_labels = {
            str(w["workload_id"]): f"{w.get('name') or w['workload_id']} ({w.get('uc_principal', '')})"
            for w in workloads
            if w.get("workload_id")
        }
        bound_workloads = st.multiselect(
            translate("data_apis.bind_workloads", locale=locale),
            options=wl_options,
            format_func=lambda wid: wl_labels.get(wid, wid),
            key="wiz_bound_workloads",
        )

        can_publish = bool(cat and sch and tbl and chosen_cols)
        if st.button(
            translate("data_apis.publish_now_btn", locale=locale),
            type="primary",
            disabled=not can_publish,
            key="wiz_publish_btn",
        ):
            dataset_id = f"{cat}.{sch}.{tbl}"
            st.session_state["data_apis_pending_confirm"] = {
                "label": f"{translate('data_apis.publish_now_btn', locale=locale)} ({dataset_id})",
                "method": "POST",
                "path": "/api/v1/console/table-api/datasets",
                "payload": {
                    "catalog": cat,
                    "schema": sch,
                    "table": tbl,
                    "allowed_columns": chosen_cols,
                    **step2_payload,
                },
                "bind_workloads": bound_workloads,
                "dataset_id": dataset_id,
                "handoff_columns": chosen_cols,
            }
            st.rerun()

        last_published = st.session_state.get("data_apis_last_published")
        if isinstance(last_published, dict) and last_published.get("dataset_id"):
            pub_id = str(last_published["dataset_id"])
            if st.button(translate("data_apis.btn_preflight", locale=locale), key="wiz_run_preflight_btn"):
                from src.ui.cache_advisor import render_preflight_summary

                render_preflight_summary(client, env_name=env_name, dataset_id=pub_id, locale=locale)
            render_handoff_card(
                pub_id,
                columns=list(last_published.get("columns") or []),
                docs_url=docs_url,
                locale=locale,
            )
            render_try_query_sandbox(
                client,
                env_name=env_name,
                dataset_id=pub_id,
                columns=list(last_published.get("columns") or []),
                locale=locale,
                key_prefix="wiz_try",
            )
        if datasets is not None:
            st.divider()
            render_client_onboarding(client, env_name=env_name, datasets=datasets, workloads=workloads, locale=locale)
