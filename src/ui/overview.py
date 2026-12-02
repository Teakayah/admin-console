"""Overview panel: service health, sync freshness, backlog metrics, partial-outage isolation."""
from __future__ import annotations

import logging

import streamlit as st
from platform_ui.chrome import render_status_card
from platform_ui.i18n import format_number_locale

from src.ui.client import ConsoleBackendClient, translate

logger = logging.getLogger(__name__)


def render_overview_panel(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    locale: str = "en",
) -> None:
    """Render platform health overview across Portal, Dictionary API, and Table Data API."""
    st.subheader(translate("overview.title", locale=locale))
    st.caption(translate("overview.subtitle", locale=locale, env=env_name))

    if st.button(translate("overview.refresh", locale=locale), key="overview_refresh_btn"):
        st.session_state.pop(f"_overview_cache_{env_name}", None)

    try:
        overview = client.get_overview(env_name)
    except Exception as exc:
        logger.warning("Failed to load overview for env '%s' (%s)", env_name, type(exc).__name__)
        st.error(translate("overview.load_error", locale=locale))
        return

    overall = str(overview.get("overall_status") or "unavailable")
    overall_label = translate(f"status.{overall}", locale=locale)
    checked_at = str(overview.get("checked_at") or "—")

    m1, m2 = st.columns(2)
    with m1:
        st.metric(translate("overview.overall_label", locale=locale), overall_label)
    with m2:
        st.metric(translate("overview.checked_at", locale=locale), checked_at)

    services = overview.get("services") or []
    cols = st.columns(max(1, len(services)))
    for idx, svc in enumerate(services):
        svc_key = str(svc.get("service") or "unknown")
        svc_label = translate(f"services.{svc_key}", locale=locale)
        status_val = str(svc.get("status") or "unavailable")
        is_stale = bool(svc.get("stale"))
        last_ok = svc.get("last_successful_at")
        last_failure = svc.get("last_failure")

        detail_parts: list[str] = []
        if is_stale:
            if last_ok:
                detail_parts.append(
                    translate("status.stale_notice", locale=locale, timestamp=last_ok)
                )
            else:
                detail_parts.append(translate("status.never_healthy", locale=locale))
        if last_failure:
            detail_parts.append(
                f"{translate('overview.last_failure', locale=locale)}: {last_failure}"
            )

        with cols[idx]:
            render_status_card(
                status_value=status_val,
                service_name=svc_label,
                watermark_iso=last_ok,
                detail=" · ".join(detail_parts),
                locale=locale,
            )
            st.caption(
                f"{translate('overview.version', locale=locale)}: {svc.get('version', 'unknown')} | "
                f"{translate('overview.git_sha', locale=locale)}: {svc.get('git_sha', 'unknown')}"
            )
            st.caption(
                f"{translate('overview.last_sync', locale=locale)}: "
                f"{svc.get('last_successful_sync_at') or translate('common.none', locale=locale)}"
            )
            metrics = svc.get("metrics") or {}
            if metrics:
                st.markdown(f"**{translate('overview.metrics', locale=locale)}**")
                for mk, mv in metrics.items():
                    formatted_val = (
                        format_number_locale(mv, locale=locale)
                        if isinstance(mv, (int, float)) and not isinstance(mv, bool)
                        else str(mv)
                    )
                    st.text(f"{mk}: {formatted_val}")
            else:
                st.caption(translate("overview.no_metrics", locale=locale))

            diag_url = svc.get("diagnostics_url")
            if diag_url:
                st.link_button(
                    translate("overview.open_diagnostics", locale=locale),
                    str(diag_url),
                )
