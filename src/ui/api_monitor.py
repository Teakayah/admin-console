"""Read-only Table Data API monitoring for the active Admin Console session."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import httpx
import streamlit as st
from platform_ui.chrome import render_status_card
from platform_ui.components import render_editorial_table, render_kpi_strip, render_notice_strip, render_section_header
from platform_ui.i18n import format_number_locale
from platform_ui.icons import material_icon
from platform_ui.notifications import render_browser_notifications

from src.ui.client import ConsoleBackendClient, translate
from src.ui.overview import format_status_timestamp, render_status_details

logger = logging.getLogger(__name__)

_HISTORY_SIZE = 12
_REFRESH_SECONDS = 30
_ALERT_CODES = ("sync_stale", "export_worker_stale", "export_queue_stalled", "server_errors_sustained")
_HEALTH_BADGES = {"healthy": "granted", "degraded": "restricted", "unavailable": "restricted"}
_TREND_KEY = "api_monitor_trend_minutes"
_TREND_WINDOW_KEY = "api_monitor_trend_window"


def _label(key: str, locale: str, **kwargs: Any) -> str:
    return translate(f"api_monitor.{key}", locale=locale, **kwargs)


def _number(value: object, *, locale: str) -> str:
    if type(value) is int and value >= 0:
        return format_number_locale(value, locale=locale)
    return translate("common.none", locale=locale)


def _probe_time(value: object, *, locale: str) -> str:
    if type(value) is int and value >= 0:
        return _label("milliseconds", locale, value=_number(value, locale=locale))
    return _number(None, locale=locale)


def render_api_monitor_controls(*, locale: str, docs_url: str | None) -> bool:
    """Render the monitor's actions alongside the environment selector."""
    st.button(translate("overview.refresh", locale=locale), key="api_monitor_refresh", icon=material_icon("refresh"))
    if docs_url:
        st.link_button(_label("open_docs", locale), docs_url, icon=material_icon("external"))
    return st.toggle(_label("auto_refresh", locale, seconds=_REFRESH_SECONDS), key="api_monitor_auto_refresh")


def _render_service_health(panel: dict[str, Any], *, locale: str) -> None:
    with st.container(key="api_monitor_summary"):
        identity, details = st.columns([2, 3], gap="medium", vertical_alignment="center")
        with identity:
            last_healthy = panel.get("last_successful_at")
            render_status_card(
                status_value=panel["status"],
                service_name=_label("service_health", locale),
                watermark_iso=format_status_timestamp(last_healthy, locale=locale) if last_healthy else None,
                locale=locale,
            )
        with details:
            render_status_details(
                [
                    (translate("overview.checked_at", locale=locale), format_status_timestamp(panel["checked_at"], locale=locale)),
                    (_label("probe_latency", locale), _probe_time(panel.get("probe_latency_ms"), locale=locale)),
                    (_label("http_status", locale), _number(panel.get("http_status"), locale=locale)),
                ],
                "admin-service-details",
            )
        if diagnostics_url := panel.get("diagnostics_url"):
            st.link_button(translate("overview.open_diagnostics", locale=locale), diagnostics_url, icon=material_icon("activity"))


def _render_traffic(metrics: dict[str, Any], *, locale: str) -> None:
    minutes = metrics.get("request_window_minutes")
    if type(minutes) is not int:
        return
    title = _label("traffic", locale)
    render_section_header(title, subtitle=_label("traffic_window", locale, minutes=minutes))
    rows = []
    for route in metrics.get("request_traffic", []):
        p95 = _probe_time(route.get("p95_ms"), locale=locale)
        if route.get("p95_overflow"):
            p95 = _label("latency_overflow", locale)
        elif type(route.get("p95_ms")) is int:
            p95 = f"≤ {p95}"
        rows.append([
            {"badge": (route["method"], "info"), "subtext": route["route"]},
            _number(route.get("requests"), locale=locale),
            _number(route.get("server_errors"), locale=locale),
            _number(route.get("throttled"), locale=locale),
            p95,
        ])
    if rows:
        render_editorial_table(
            [_label(key, locale) for key in ("route", "requests", "server_errors", "throttled", "p95")],
            rows, caption=title, right_align_cols={1, 2, 3, 4},
        )
    else:
        render_notice_strip(_label("no_traffic", locale), icon="activity")


def _render_trend(trend: dict[str, Any], *, locale: str) -> None:
    title = _label("trend", locale)
    render_section_header(title, subtitle=_label("trend_scope", locale))
    series = trend["series"]
    def set_window() -> None:
        minutes = st.session_state[_TREND_KEY]
        if minutes in (15, 60):
            st.session_state[_TREND_WINDOW_KEY] = minutes

    with st.container(horizontal=True, vertical_alignment="bottom"):
        st.selectbox(
            _label("trend_period", locale), (15, 60),
            index=1 if st.session_state.get(_TREND_WINDOW_KEY) == 60 else 0,
            format_func=lambda minutes: _label("trend_minutes", locale, minutes=minutes),
            key=_TREND_KEY, on_change=set_window, width=140,
        )
        if not series:
            render_notice_strip(_label("trend_empty", locale), icon="activity")
            return
        route = st.selectbox(
            _label("route", locale), list(series),
            format_func=lambda name: name or _label("all_routes", locale),
            key="api_monitor_trend_route", width=390,
        )
        metric = st.selectbox(
            _label("trend_metric", locale), ("requests", "error_rate", "p95_ms"),
            format_func=lambda key: _label(f"trend_{key}", locale),
            key="api_monitor_trend_metric", width=170,
        )

    points = series[route]
    metric_label = _label(f"trend_{metric}", locale)
    if any(point[metric] is not None for point in points):
        plot_data = [
            {"minute_ms": int(datetime.fromisoformat(point["minute"]).timestamp() * 1000), "value": point[metric]}
            for point in points
        ]
        start, end = plot_data[0]["minute_ms"], plot_data[-1]["minute_ms"]
        maximum = max(point["value"] for point in plot_data if point["value"] is not None)
        st.vega_lite_chart(
            spec={
                "description": f"{title} · {metric_label}",
                "background": "transparent",
                "data": {"name": "api_trend"},
                "datasets": {"api_trend": plot_data},
                "mark": {"type": "line", "point": True, "invalid": "break-paths-show-domains"},
                "encoding": {
                    "x": {
                        "field": "minute_ms", "type": "temporal", "title": _label("trend_time", locale),
                        "scale": {"type": "utc", "domain": [start, max(end, start + 60000)]},
                        "axis": {"format": "%H:%M", "tickCount": 4},
                    },
                    "y": {
                        "field": "value", "type": "quantitative", "title": metric_label,
                        "scale": {"domain": [0, max(1, maximum)]},
                    },
                    "tooltip": [
                        {"field": "minute_ms", "type": "temporal", "timeUnit": "utchoursminutes",
                         "format": "%H:%M", "title": _label("trend_time", locale)},
                        {"field": "value", "type": "quantitative", "title": metric_label},
                    ],
                },
            },
            height=215,
        )
    else:
        render_notice_strip(_label("trend_metric_empty", locale), icon="activity")
    if metric == "p95_ms":
        note = "trend_overflow" if any(point["p95_overflow"] for point in points) else "trend_latency_estimate"
        st.caption(_label(note, locale))
    with st.expander(_label("trend_data", locale)):
        render_editorial_table(
            [_label("trend_time", locale), metric_label],
            [
                [
                    format_status_timestamp(point["minute"], locale=locale),
                    _label("latency_overflow", locale) if metric == "p95_ms" and point["p95_overflow"]
                    else str(point[metric]) if isinstance(point[metric], float)
                    else _number(point[metric], locale=locale),
                ]
                for point in reversed(points)
            ],
            caption=title, right_align_cols={1},
        )


def _render_alerts(evaluation: dict[str, Any], *, locale: str, env_name: str) -> None:
    for code in _ALERT_CODES:
        if code not in evaluation.get("active", []):
            continue
        detail = evaluation.get("details", {}).get(code, {})
        since = detail.get("since")
        render_notice_strip(
            _label(code, locale), badge=_label("active_alert", locale), badge_variant="restricted", icon="activity",
            meta=_label("alert_since", locale, timestamp=format_status_timestamp(since, locale=locale)) if since else None,
        )
        for check in detail.get("checks", []):
            seconds = check["seconds"]
            st.caption(_label(
                "alert_elapsed", locale, signal=_label(f'alert_signal_{check["signal"]}', locale),
                observed=_label("alert_seconds", locale, count=_number(seconds, locale=locale))
                if seconds is not None else _label("alert_no_observation", locale),
                threshold=_number(check["threshold_seconds"], locale=locale),
            ))
        routes = detail.get("routes", {})
        if routes:
            st.caption(_label("alert_error_threshold", locale, count=detail["minimum_errors"], rate=detail["minimum_error_rate"]))
            render_editorial_table(
                [_label("route", locale), _label("alert_earlier_minute", locale), _label("alert_latest_minute", locale)],
                [
                    [
                        {"text": route, "mono": True},
                        *[_label("alert_error_count", locale, **sample) for sample in observations],
                    ]
                    for route, observations in routes.items()
                ],
                caption=_label("server_errors_sustained", locale), right_align_cols={1, 2},
            )
            if st.button(_label("alert_show_errors", locale), key="api_monitor_alert_errors", icon=material_icon("search")):
                st.session_state["api_monitor_alert_filter"] = (env_name, list(routes))
                st.session_state["api_monitor_error_search"] = ""
        if code in {"export_queue_stalled", "export_worker_stale"} and st.button(
            _label("alert_open_exports", locale), key=f"api_monitor_{code}_exports", icon=material_icon("arrow"),
        ):
            st.session_state["ac_tab"] = "operations"
            st.rerun()


def _render_worker_activity(panel: dict[str, Any], *, locale: str) -> None:
    metrics = panel["metrics"]
    render_section_header(_label("activity", locale))
    oldest = metrics.get("oldest_queued_export_age_seconds")
    oldest_label = _label("oldest_export", locale, value=_number(oldest, locale=locale)) if type(oldest) is int else ""
    render_kpi_strip([
        {
            "eyebrow": _label(key, locale),
            "value": _number(metrics.get(key), locale=locale),
            "meta": oldest_label if key == "queued_exports" else "",
        }
        for key in ("active_executions", "queued_exports", "running_exports", "failed_exports_last_hour")
    ])
    render_status_details(
        [
            (_label(key, locale), format_status_timestamp(value, locale=locale))
            for key, value in (
                ("last_snapshot", panel.get("last_successful_sync_at")),
                ("last_sync_worker", metrics.get("sync_worker_at")),
                ("last_export_worker", metrics.get("export_worker_at")),
            )
        ],
        "admin-service-details",
    )


def _render_request_errors(errors: list[dict[str, Any]], *, locale: str, env_name: str) -> None:
    filter_env, routes = st.session_state.get("api_monitor_alert_filter", (None, []))
    if filter_env != env_name:
        routes = []
    if not errors and not routes:
        return
    title = _label("request_errors", locale)
    with st.expander(title, icon=material_icon("search"), expanded=bool(routes)):
        if routes:
            st.caption(_label("alert_showing_errors", locale))
            if st.button(_label("alert_clear_filter", locale), key="api_monitor_clear_alert_filter"):
                st.session_state.pop("api_monitor_alert_filter", None)
                routes = []
        search = st.text_input(_label("find_correlation", locale), max_chars=128, key="api_monitor_error_search").strip()
        rows = [
            [
                format_status_timestamp(row["checked_at"], locale=locale),
                {"badge": (row["method"], "info"), "subtext": row["route"]},
                {"badge": (_number(row["status"], locale=locale), "restricted")},
                {"text": row["correlation_id"], "mono": True},
            ]
            for row in errors
            if (not search or row["correlation_id"] == search)
            and (not routes or (row["status"] >= 500 and f'{row["method"]} {row["route"]}' in routes))
        ]
        if rows:
            render_editorial_table(
                [translate("overview.checked_at", locale=locale), _label("route", locale),
                 _label("http_status", locale), translate("audit.col_corr", locale=locale)],
                rows, caption=title,
            )
        else:
            render_notice_strip(_label("error_not_found" if search else "alert_no_recent_errors", locale), icon="search")


def _render_history(panel: dict[str, Any], *, env_name: str, locale: str) -> None:
    by_environment = st.session_state.setdefault("api_monitor_checks", {})
    history = by_environment.setdefault(env_name, [])
    history.insert(0, (panel["checked_at"], panel["status"], panel.get("probe_latency_ms"), panel.get("http_status")))
    del history[_HISTORY_SIZE:]

    title = _label("recent_checks", locale)
    with st.expander(title, icon=material_icon("clock")):
        st.caption(_label("history_scope", locale))
        render_editorial_table(
            [translate("overview.checked_at", locale=locale), _label("status", locale),
             _label("probe_latency", locale), _label("http_status", locale)],
            [
                [
                    format_status_timestamp(time, locale=locale),
                    {"badge": (translate(f"status.{status}", locale=locale), _HEALTH_BADGES.get(status, "default"))},
                    _probe_time(ms, locale=locale),
                    _number(code, locale=locale),
                ]
                for time, status, ms, code in history
            ],
            caption=title, right_align_cols={2, 3},
        )


def render_api_monitor(
    client: ConsoleBackendClient, *, env_name: str, env_label: str, locale: str, auto_refresh: bool,
) -> None:
    """Inspect a selected environment and optionally refresh while this page is open."""
    follow = {}
    try:
        follow = client.get_table_api_follow(env_name)
        if st.button(
            _label("unfollow" if follow["following"] else "follow", locale), key="api_monitor_follow",
        ):
            client.set_table_api_follow(env_name, not follow["following"])
            st.rerun()
    except httpx.HTTPError:
        render_notice_strip(_label("follow_unavailable", locale), icon="activity")

    following = follow.get("following", False)
    if following:
        st.caption(_label("follow_notice", locale, environment=env_label))

    @st.fragment(run_every=_REFRESH_SECONDS if auto_refresh or following else None)
    def live_status() -> None:
        try:
            panel = client.get_table_api_status(env_name, trend_minutes=st.session_state.get(_TREND_WINDOW_KEY, 15))
        except httpx.HTTPError as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            logger.warning("Table Data API monitor request failed (%s)", status)
            render_notice_strip(
                _label("load_error", locale), badge=translate("status.unavailable", locale=locale), badge_variant="restricted",
            )
            return

        if following:
            events = [] if panel["stale"] else panel["metrics"].get("notification_events", [])
            render_browser_notifications(
                scope=follow["browser_scope"], locale=locale,
                query={"notification_view": "api_monitor", "env": env_name},
                events=[
                    {
                        "id": event["id"],
                        "title": _label("notification_firing" if event["state"] == "firing" else "notification_resolved", locale),
                        "body": _label("notification_message", locale, environment=env_label),
                    }
                    for event in events
                ],
            )
        _render_service_health(panel, locale=locale)
        with st.container(key="api_monitor_data"):
            if panel["stale"]:
                render_notice_strip(_label("stale_activity", locale), icon="clock")
            else:
                metrics = panel["metrics"]
                alert_evaluation = metrics.get("alert_evaluation")
                if isinstance(alert_evaluation, dict):
                    _render_alerts(alert_evaluation, locale=locale, env_name=env_name)
                filter_active = st.session_state.get("api_monitor_alert_filter", (None, []))[0] == env_name
                if filter_active:
                    _render_request_errors(metrics.get("recent_request_errors", []), locale=locale, env_name=env_name)
                if "request_trend" in metrics:
                    _render_trend(metrics["request_trend"], locale=locale)
                _render_traffic(metrics, locale=locale)
                _render_worker_activity(panel, locale=locale)
                if not filter_active:
                    _render_request_errors(metrics.get("recent_request_errors", []), locale=locale, env_name=env_name)
            _render_history(panel, env_name=env_name, locale=locale)

    live_status()
