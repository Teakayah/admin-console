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

from src.ui.cache_advisor import render_cache_advisor
from src.ui.client import ConsoleBackendClient, translate
from src.ui.monitoring import REFRESH_SECONDS, monitor_fragment
from src.ui.overview import format_status_timestamp, readiness_rows, render_status_details

logger = logging.getLogger(__name__)

_HISTORY_SIZE = 12
_ALERT_CODES = (
    "sync_stale",
    "export_worker_stale",
    "export_queue_stalled",
    "server_errors_sustained",
    "cache_hit_rate_low",
    "cache_backend_bypass",
    "warmup_failed",
    "warmup_overdue",
    "schema_drift_detected",
)
_WARMUP_BADGES = {
    "idle": "default",
    "completed": "granted",
    "partial_failure": "accent",
    "held_dq_failed": "accent",
    "failed": "restricted",
}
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
    monitoring = st.session_state.get("data_apis_subtab_override", st.session_state.get("data_apis_subtab")) == "monitoring"
    if not monitoring:
        st.button(translate("overview.refresh", locale=locale), key="data_apis_refresh", icon=material_icon("refresh"))
    if docs_url:
        st.link_button(_label("open_docs", locale), docs_url, icon=material_icon("external"))
    return monitoring and st.toggle(_label("auto_refresh", locale, seconds=REFRESH_SECONDS), key="api_monitor_auto_refresh")


def _render_service_health(panel: dict[str, Any], *, locale: str, following: bool = False) -> None:
    metrics = {} if panel["stale"] else panel["metrics"]
    counts = []
    alerts = (metrics.get("alert_evaluation") or {}).get("active")
    if isinstance(alerts, list):
        counts.append((_label("active_alert_count", locale), _number(len(alerts), locale=locale)))
    events = metrics.get("notification_events")
    if following and isinstance(events, list):
        counts.append((_label("notification_count", locale), _number(len(events), locale=locale)))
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
                    *readiness_rows(panel, locale=locale),
                    *counts,
                ],
                "admin-service-details",
            )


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
            st.session_state["api_monitor_expand_exports"] = True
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


def _render_request_errors(errors: list[dict[str, Any]] | None, *, locale: str, env_name: str) -> None:
    filter_env, routes = st.session_state.get("api_monitor_alert_filter", (None, []))
    if filter_env != env_name:
        routes = []
    title = _label("request_errors", locale)
    search_active = bool(st.session_state.get("api_monitor_error_search"))
    with st.expander(title, icon=material_icon("search"), expanded=bool(routes or search_active)):
        if routes:
            st.caption(_label("alert_showing_errors", locale))
            if st.button(_label("alert_clear_filter", locale), key="api_monitor_clear_alert_filter"):
                st.session_state.pop("api_monitor_alert_filter", None)
                routes = []
        search = st.text_input(_label("find_correlation", locale), max_chars=128, key="api_monitor_error_search").strip()
        if errors is None:
            render_notice_strip(_label("errors_unavailable", locale), icon="search")
            return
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
            message = "error_not_found" if search else "alert_no_recent_errors" if routes else "no_recent_errors"
            render_notice_strip(_label(message, locale), icon="search")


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


def _render_daily_warmup_strip(
    metrics: dict[str, Any], *, locale: str, can_operate: bool,
) -> None:
    warm = metrics.get("warmup_summary") if isinstance(metrics.get("warmup_summary"), dict) else {}
    csum = metrics.get("cache_summary") if isinstance(metrics.get("cache_summary"), dict) else {}
    if not warm and not csum:
        return
    render_section_header(_label("daily_refresh", locale), subtitle=_label("daily_refresh_desc", locale))
    warm_status = str(warm.get("status") or "idle")
    status_label_key = "warmup_failed_badge" if warm_status == "failed" else f"warmup_{warm_status}"
    cov = csum.get("warmup_coverage_pct")
    cov_text = f"{cov}%" if isinstance(cov, (int, float)) else translate("common.none", locale=locale)
    render_kpi_strip([
        {"eyebrow": _label("warmup_status", locale), "value": _label(status_label_key, locale)},
        {"eyebrow": _label("warmup_coverage", locale), "value": cov_text},
        {"eyebrow": _label("pages_warmed", locale), "value": _number(warm.get("pages_warmed"), locale=locale)},
        {
            "eyebrow": _label("last_refresh", locale),
            "value": format_status_timestamp(warm.get("completed_at"), locale=locale)
            if warm.get("completed_at")
            else translate("common.none", locale=locale),
        },
    ])
    if can_operate and st.button(
        _label("refresh_warm_all", locale),
        key="api_monitor_refresh_warm_btn",
        icon=material_icon("refresh"),
    ):
        st.session_state["data_apis_pending_confirm"] = {
            "label": _label("refresh_warm_all", locale),
            "method": "POST",
            "path": "/api/v1/console/table-api/cache/refresh",
            "payload": {"trigger": "manual"},
        }
        st.rerun()
    with st.expander(_label("etl_webhook", locale)):
        st.code(
            'curl -X POST "${TABLE_DATA_API_BASE_URL}/api/v1/admin/cache/refresh" \\\n'
            '  -H "Authorization: Bearer ${TABLE_DATA_ADMIN_TOKEN}" \\\n'
            '  -H "X-Target-Environment: ${ENVIRONMENT}" \\\n'
            '  -H "Idempotency-Key: daily-$(date +%Y-%m-%d)" \\\n'
            "  -H 'Content-Type: application/json' -d '{\"trigger\":\"daily_etl\"}'",
            language="bash",
        )


def _render_cache_offload(metrics: dict[str, Any], *, locale: str) -> None:
    csum = metrics.get("cache_summary")
    if not isinstance(csum, dict):
        return
    render_section_header(_label("cache_offload", locale))
    hit_p95 = csum.get("hit_p95_ms")
    miss_p95 = csum.get("miss_p95_ms")
    p95_split = f"{_probe_time(hit_p95, locale=locale)} / {_probe_time(miss_p95, locale=locale)}"
    saved_ms = csum.get("latency_saved_ms")
    saved_meta = _label("latency_saved", locale, ms=saved_ms) if isinstance(saved_ms, int) else ""
    total_kb = round(int(csum.get("total_cached_bytes") or 0) / 1024, 1)
    saved_sec = csum.get("estimated_warehouse_seconds_saved", 0.0)
    saved_dbu = csum.get("estimated_dbu_saved", 0.0)
    render_kpi_strip([
        {"eyebrow": _label("hit_rate", locale), "value": f"{csum.get('hit_rate_pct', 0.0)}%"},
        {"eyebrow": _label("queries_avoided", locale), "value": _number(csum.get("warehouse_queries_avoided"), locale=locale)},
        {"eyebrow": _label("hit_vs_miss_p95", locale), "value": p95_split, "meta": saved_meta},
        {"eyebrow": _label("compute_saved", locale), "value": f"{saved_dbu} DBU", "meta": _label("compute_saved_meta", locale, seconds=saved_sec, dbu=saved_dbu)},
        {
            "eyebrow": _label("cache_footprint", locale),
            "value": f"{total_kb} KB",
            "meta": _label(
                "cache_footprint_meta",
                locale,
                entries=_number(csum.get("total_cached_entries"), locale=locale),
                bypasses=_number(csum.get("bypasses"), locale=locale),
            ),
        },
    ])
    if metrics.get("dq_held_datasets"):
        render_notice_strip(
            f"{_label('warmup_held_dq_failed', locale)}: {', '.join(metrics['dq_held_datasets'])}",
            badge="DQ",
            badge_variant="accent",
            icon="warning",
        )
    if metrics.get("schema_drift_datasets"):
        render_notice_strip(
            f"{_label('schema_drift_detected', locale)} ({', '.join(metrics['schema_drift_datasets'].keys())})",
            badge="DRIFT",
            badge_variant="restricted",
            icon="warning",
        )

    cache_trend = metrics.get("cache_trend")
    if isinstance(cache_trend, dict) and cache_trend.get("series"):
        points = cache_trend["series"]
        plot_rows = [
            {"minute_ms": int(datetime.fromisoformat(p["minute"]).timestamp() * 1000), "value": p["hit_rate_pct"]}
            for p in points
            if p.get("hit_rate_pct") is not None
        ]
        if plot_rows:
            start_ms, end_ms = plot_rows[0]["minute_ms"], plot_rows[-1]["minute_ms"]
            st.caption(_label("cache_trend", locale))
            st.vega_lite_chart(
                spec={
                    "description": _label("cache_trend", locale),
                    "background": "transparent",
                    "data": {"name": "cache_trend"},
                    "datasets": {"cache_trend": plot_rows},
                    "mark": {"type": "line", "point": True},
                    "encoding": {
                        "x": {
                            "field": "minute_ms", "type": "temporal", "title": _label("trend_time", locale),
                            "scale": {"type": "utc", "domain": [start_ms, max(end_ms, start_ms + 60000)]},
                            "axis": {"format": "%H:%M", "tickCount": 4},
                        },
                        "y": {
                            "field": "value", "type": "quantitative", "title": _label("hit_rate", locale),
                            "scale": {"domain": [0, 100]},
                        },
                    },
                },
                height=190,
            )

    per_ds = metrics.get("dataset_cache_metrics") or []
    if per_ds:
        render_section_header(_label("per_dataset_cache", locale), level=3)
        render_editorial_table(
            [
                _label("col_dataset", locale),
                _label("col_cache_mode", locale),
                _label("col_hit_rate", locale),
                _label("col_hits_misses", locale),
                _label("col_p95_split", locale),
                _label("col_offloaded", locale),
                _label("col_epoch", locale),
            ],
            [
                [
                    {"text": str(ds.get("dataset_id") or ""), "mono": True},
                    {"badge": (
                        f"{ds.get('cache_scope', 'private')} · {ds.get('cache_ttl_seconds', 0)}s",
                        "granted" if ds.get("cache_scope") == "group_shared" else "info",
                    )},
                    f"{ds.get('hit_rate_pct', 0.0)}%",
                    f"{ds.get('hits_total', 0)} / {ds.get('misses', 0)}",
                    f"{_probe_time(ds.get('hit_p95_ms'), locale=locale)} / {_probe_time(ds.get('miss_p95_ms'), locale=locale)}",
                    _number(ds.get("warehouse_queries_avoided"), locale=locale),
                    _number(ds.get("active_epoch"), locale=locale),
                ]
                for ds in per_ds
            ],
            caption=_label("per_dataset_cache", locale),
            right_align_cols={2, 3, 4, 5, 6},
        )


def _render_exports_section(
    client: ConsoleBackendClient, *, env_name: str, can_operate: bool, locale: str,
) -> None:
    title = _label("exports_title", locale)
    expanded = bool(st.session_state.pop("api_monitor_expand_exports", False))
    with st.expander(title, expanded=expanded):
        resp = client.request("GET", "/api/v1/console/table-api/exports", params={"env": env_name})
        if resp.status_code != 200:
            render_notice_strip(_label("errors_unavailable", locale), icon="activity")
            return
        payload = resp.json()
        exports = payload.get("exports", []) if isinstance(payload, dict) else payload
        if not exports:
            render_notice_strip(_label("exports_empty", locale), icon="activity")
            return
        render_editorial_table(
            [
                translate("operations.export_col_id", locale=locale),
                translate("operations.export_col_table", locale=locale),
                translate("operations.export_col_status", locale=locale),
                translate("operations.export_col_caller", locale=locale),
            ],
            [
                [
                    {"text": str(exp.get("job_id") or ""), "mono": True},
                    {"text": str(exp.get("table_full_name") or ""), "mono": True},
                    {"badge": (str(exp.get("status") or ""), "info")},
                    str(exp.get("caller_email") or ""),
                ]
                for exp in exports
            ],
            caption=title,
        )
        if can_operate:
            active_jobs = [exp for exp in exports if exp.get("status") in {"queued", "running"}]
            for exp in active_jobs:
                jid = str(exp.get("job_id") or "")
                if st.button(f"{_label('cancel_export', locale)} ({jid})", key=f"api_monitor_cancel_exp_{jid}"):
                    st.session_state["data_apis_pending_confirm"] = {
                        "label": f"{translate('operations.cancel_export', locale=locale)} ({jid})",
                        "method": "POST",
                        "path": f"/api/v1/console/actions/table-api/exports/{jid}/cancel",
                        "payload": None,
                    }
                    st.rerun()


def render_api_monitor(
    client: ConsoleBackendClient, *, env_name: str, env_label: str, locale: str, auto_refresh: bool,
    can_operate: bool = False,
) -> None:
    """Inspect a selected environment and optionally refresh while this page is open."""
    follow = {}
    try:
        follow = client.get_table_api_follow(env_name)
    except httpx.HTTPError:
        render_notice_strip(_label("follow_unavailable", locale), icon="activity")

    following = follow.get("following", False)

    @monitor_fragment(
        client, env_name=env_name, locale=locale, tab="data_apis", refresh=auto_refresh or following,
    )
    def live_status() -> None:
        with st.container(horizontal=True, vertical_alignment="center"):
            st.button(translate("overview.refresh", locale=locale), key="api_monitor_refresh", icon=material_icon("refresh"))
            if follow and st.button(_label("unfollow" if following else "follow", locale), key="api_monitor_follow"):
                try:
                    client.set_table_api_follow(env_name, not following)
                except httpx.HTTPError:
                    render_notice_strip(_label("follow_unavailable", locale), icon="activity")
                else:
                    st.rerun()
            if following:
                st.caption(_label("follow_notice", locale, environment=env_label))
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
        _render_service_health(panel, locale=locale, following=following)
        with st.container(key="api_monitor_data"):
            if panel["stale"]:
                render_notice_strip(_label("stale_activity", locale), icon="clock")
                _render_request_errors(None, locale=locale, env_name=env_name)
            else:
                metrics = panel["metrics"]
                alert_evaluation = metrics.get("alert_evaluation")
                if isinstance(alert_evaluation, dict):
                    _render_alerts(alert_evaluation, locale=locale, env_name=env_name)
                filter_active = st.session_state.get("api_monitor_alert_filter", (None, []))[0] == env_name
                if filter_active:
                    _render_request_errors(metrics.get("recent_request_errors", []), locale=locale, env_name=env_name)
                _render_daily_warmup_strip(metrics, locale=locale, can_operate=can_operate)
                _render_cache_offload(metrics, locale=locale)
                render_cache_advisor(
                    client,
                    env_name=env_name,
                    metrics=metrics,
                    can_operate=can_operate,
                    locale=locale,
                )
                if "request_trend" in metrics:
                    _render_trend(metrics["request_trend"], locale=locale)
                _render_traffic(metrics, locale=locale)
                _render_worker_activity(panel, locale=locale)
                _render_exports_section(client, env_name=env_name, can_operate=can_operate, locale=locale)
                if not filter_active:
                    _render_request_errors(metrics.get("recent_request_errors", []), locale=locale, env_name=env_name)
            _render_history(panel, env_name=env_name, locale=locale)

    live_status()
