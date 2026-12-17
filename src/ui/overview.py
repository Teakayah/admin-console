"""Service status, sync freshness, and diagnostics for the selected environment."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import escape
from typing import Any

import streamlit as st
from platform_ui.chrome import render_status_card
from platform_ui.i18n import format_date_locale, format_number_locale

from src.ui.client import ConsoleBackendClient, translate

logger = logging.getLogger(__name__)


def format_status_timestamp(raw: Any, *, locale: str) -> str:
    if not raw:
        return translate("common.none", locale=locale)
    try:
        date = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return str(raw)
    date = date.astimezone(timezone.utc) if date.tzinfo else date
    return f"{format_date_locale(date.isoformat(), locale=locale)} · {date:%H:%M:%S} UTC"


def render_status_details(rows: list[tuple[str, str]], css_class: str) -> None:
    content = "".join(
        f"<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>"
        for label, value in rows
    )
    st.html(f'<dl class="{css_class}">{content}</dl>')


def readiness_rows(service: dict[str, Any], *, locale: str) -> list[tuple[str, str]]:
    readiness = service.get("readiness") or {}
    status = readiness.get("status")
    label_key = {
        "ready": "overview.readiness_ready",
        "not_ready": "overview.readiness_not_ready",
    }.get(status, "status.unavailable")
    value = translate(label_key, locale=locale)
    if (http_status := readiness.get("http_status")) is not None:
        value = f"{value} · HTTP {http_status}"
    rows = [(translate("overview.readiness", locale=locale), value)]
    if (store_ok := readiness.get("store_ok")) is not None:
        rows.append((
            translate("overview.readiness_storage", locale=locale),
            translate("overview.storage_reachable" if store_ok else "status.unavailable", locale=locale),
        ))
    return rows


def _render_service(service: dict[str, Any], *, locale: str) -> None:
    service_key = str(service.get("service") or "unknown")
    service_name = translate(f"services.{service_key}", locale=locale)
    status = str(service.get("status") or "unavailable")
    last_healthy = service.get("last_successful_at")
    stale = bool(service.get("stale"))
    failure = service.get("last_failure")

    with st.container(key=f"admin_service_{service_key}"):
        identity, details = st.columns([3, 7], gap="medium")
        with identity:
            render_status_card(
                status_value=status,
                service_name=service_name,
                watermark_iso=format_status_timestamp(last_healthy, locale=locale) if last_healthy else None,
                locale=locale,
            )
        with details:
            rows = [
                (translate("overview.last_sync", locale=locale), format_status_timestamp(service.get("last_successful_sync_at"), locale=locale)),
                (translate("overview.version", locale=locale), str(service.get("version") or translate("common.none", locale=locale))),
                (translate("overview.git_sha", locale=locale), str(service.get("git_sha") or translate("common.none", locale=locale))),
                *readiness_rows(service, locale=locale),
            ]
            if failure:
                rows.append((translate("overview.last_failure", locale=locale), str(failure)))
            render_status_details(rows, "admin-service-details")
            if service_key == "table_data_api" and st.button(
                translate("overview.open_data_apis", locale=locale),
                key="overview_open_data_apis_btn",
            ):
                st.session_state["ac_tab"] = "data_apis"
                st.session_state["data_apis_subtab_override"] = "monitoring"
                st.rerun()
            if stale:
                if last_healthy:
                    st.caption(translate("status.stale_notice", locale=locale, timestamp=format_status_timestamp(last_healthy, locale=locale)))
                else:
                    st.caption(translate("status.never_healthy", locale=locale))

            metrics = service.get("metrics") or {}
            if metrics:
                with st.expander(translate("overview.metrics", locale=locale)):
                    render_status_details(
                        [
                            (key, format_number_locale(value, locale=locale)
                             if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value))
                            for key, value in metrics.items()
                        ],
                        "admin-service-details",
                    )


def render_overview_panel(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    env_label: str,
    locale: str = "en",
) -> None:
    """Render platform health while preserving the API's partial-outage states."""
    with st.container(horizontal=True, vertical_alignment="center"):
        st.button(translate("overview.refresh", locale=locale), key="overview_refresh_btn")
        st.caption(translate("overview.subtitle", locale=locale, env=env_label))
    try:
        overview = client.get_overview(env_name)
    except Exception as exc:
        logger.warning("Failed to load overview for env '%s' (%s)", env_name, type(exc).__name__)
        st.error(translate("overview.load_error", locale=locale))
        return

    status = str(overview.get("overall_status") or "unavailable")
    if status not in {"healthy", "degraded", "unavailable"}:
        status = "unavailable"
    label = escape(translate(f"status.{status}", locale=locale))
    checked = escape(format_status_timestamp(overview.get("checked_at"), locale=locale))
    st.html(
        '<dl class="admin-health-summary">'
        f'<div><dt>{escape(translate("overview.overall_label", locale=locale))}</dt>'
        f'<dd><span class="platform-state platform-state-{status}">{label}</span></dd></div>'
        f'<div><dt>{escape(translate("overview.checked_at", locale=locale))}</dt><dd>{checked}</dd></div>'
        '</dl>'
    )
    for service in overview.get("services") or []:
        _render_service(service, locale=locale)
