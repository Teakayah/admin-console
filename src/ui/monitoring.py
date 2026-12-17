"""Session checks for partial reruns of the Admin Console's live panels."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import streamlit as st

from src.ui.client import ConsoleBackendClient

REFRESH_SECONDS = 30


def _identity(user: dict[str, Any] | None) -> tuple | None:
    if not user or not user.get("oid"):
        return None
    return (
        user["oid"], user.get("primary_role"), user.get("auth_mode"),
        frozenset(user.get("roles") or ()), frozenset(user.get("groups") or ()),
        frozenset(user.get("allowed_environments") or ()),
    )


def bind_monitor_session(user: dict[str, Any] | None) -> None:
    """Discard user-specific state before rendering a different operator or role."""
    identity = _identity(user)
    if st.session_state.get("_ac_monitor_identity") != identity:
        for key in ("_ac_envs_cache", "api_monitor_checks", "api_monitor_alert_filter",
                    "api_monitor_error_search", "ops_pending_confirm", "brand_pending_confirm",
                    "gov_pending_confirm", "data_apis_pending_confirm", "data_apis_last_published"):
            st.session_state.pop(key, None)
        st.session_state["_ac_monitor_identity"] = identity


def monitor_fragment(
    client: ConsoleBackendClient, *, env_name: str, locale: str, tab: str, refresh: bool,
) -> Callable:
    """Run the initial render under app authentication and recheck every partial run."""
    expected = st.session_state.get("_ac_monitor_identity")

    def decorate(render: Callable[[], None]) -> Callable[[], None]:
        first_render = True

        @st.fragment(run_every=REFRESH_SECONDS if refresh else None)
        def panel() -> None:
            nonlocal first_render
            if not first_render:
                try:
                    current = _identity(client.get_session_status().get("user"))
                except httpx.HTTPError:
                    current = None
                if (
                    current is None or current != expected
                    or st.session_state.get("ac_env") != env_name
                    or st.session_state.get("ac_locale") != locale
                    or st.session_state.get("ac_tab") != tab
                    or (tab == "data_apis" and st.session_state.get("data_apis_subtab") != "monitoring")
                ):
                    st.rerun()
                    return
            first_render = False
            render()

        return panel

    return decorate
