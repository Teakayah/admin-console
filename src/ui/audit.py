"""Unified Audit Trail panel: cross-service search by correlation_id, service, actor, action, outcome."""
from __future__ import annotations

import streamlit as st

from src.ui.client import ConsoleBackendClient, translate


def render_audit_panel(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    locale: str = "en",
) -> None:
    """Render Unified Audit Trail search across Admin Console and all 3 downstream services."""
    st.caption(translate("audit.subtitle", locale=locale))
    prefill = st.session_state.pop("audit_prefill", None)
    if isinstance(prefill, dict):
        if prefill.get("service") is not None:
            st.session_state["audit_filter_service"] = str(prefill["service"])
        if prefill.get("action") is not None:
            st.session_state["audit_filter_action"] = str(prefill["action"])
        if prefill.get("correlation_id") is not None:
            st.session_state["audit_filter_corr"] = str(prefill["correlation_id"])

    f1, f2, f3, f4, f5 = st.columns(5)
    with f1:
        corr_id = st.text_input(
            translate("audit.filter_corr", locale=locale),
            placeholder=translate("audit.filter_corr_placeholder", locale=locale),
            key="audit_filter_corr",
        )
    with f2:
        service_opt = st.selectbox(
            translate("audit.filter_service", locale=locale),
            options=["", "admin-console", "portal", "dictionary_api", "table_data_api"],
            format_func=lambda v: (
                translate("audit.filter_all_services", locale=locale)
                if v == ""
                else translate(f"services.{v}", locale=locale)
            ),
            key="audit_filter_service",
        )
    with f3:
        actor = st.text_input(
            translate("audit.filter_actor", locale=locale),
            placeholder=translate("audit.filter_actor_placeholder", locale=locale),
            key="audit_filter_actor",
        )
    with f4:
        action = st.text_input(
            translate("audit.filter_action", locale=locale),
            placeholder=translate("audit.filter_action_placeholder", locale=locale),
            key="audit_filter_action",
        )
    with f5:
        outcome_opt = st.selectbox(
            translate("audit.filter_outcome", locale=locale),
            options=["", "success", "error", "denied", "conflict", "unavailable"],
            format_func=lambda v: (
                translate("audit.filter_all_outcomes", locale=locale) if v == "" else v
            ),
            key="audit_filter_outcome",
        )

    st.button(translate("audit.apply_filters", locale=locale), key="audit_search_btn")

    params: dict[str, str] = {"env": env_name}
    if corr_id.strip():
        params["correlation_id"] = corr_id.strip()
    if service_opt:
        params["service"] = service_opt
    if actor.strip():
        params["actor"] = actor.strip()
    if action.strip():
        params["action"] = action.strip()
    if outcome_opt:
        params["outcome"] = outcome_opt

    resp = client.request("GET", "/api/v1/console/audit", params=params)
    if resp.status_code >= 400:
        st.error(f"HTTP {resp.status_code}")
        return

    payload = resp.json()
    unavailable = payload.get("unavailable_services") or []
    if unavailable:
        st.warning(
            translate(
                "audit.partial_warning",
                locale=locale,
                services=", ".join(unavailable),
            )
        )

    events = payload.get("events") or []
    if not events:
        st.info(translate("audit.empty", locale=locale))
        return

    rows = [
        {
            translate("audit.col_time", locale=locale): ev.get("created_at", ""),
            translate("audit.col_corr", locale=locale): ev.get("correlation_id", ""),
            translate("audit.col_service", locale=locale): ev.get("service", ""),
            translate("audit.col_actor", locale=locale): ev.get("actor_email", ""),
            translate("audit.col_role", locale=locale): ev.get("actor_role", ""),
            translate("audit.col_action", locale=locale): ev.get("action", ""),
            translate("audit.col_resource", locale=locale): ev.get("resource", ""),
            translate("audit.col_outcome", locale=locale): ev.get("outcome", ""),
        }
        for ev in events
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)
