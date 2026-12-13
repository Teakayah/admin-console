"""Cache Optimization Advisor & Catalog Entra ID permission drift panel for 02 Data APIs."""
from __future__ import annotations

import uuid
from typing import Any

import httpx
import streamlit as st
from platform_ui.components import render_editorial_table, render_notice_strip, render_section_header

from src.ui.client import ConsoleBackendClient, translate


def _extract_error(resp: Any) -> str:
    try:
        data = resp.json()
        return str(data.get("detail") or data)
    except Exception:
        return f"HTTP {getattr(resp, 'status_code', '?')}"


def _safe_json_get(
    client: ConsoleBackendClient,
    path: str,
    *,
    env_name: str,
    params: dict[str, Any] | None = None,
) -> Any:
    try:
        resp = client.request("GET", path, params={"env": env_name, **(params or {})})
        if resp.status_code == 200:
            return resp.json()
    except httpx.HTTPError:
        return None
    return None


def _is_pinned(hot: dict[str, Any], warmup_queries: list[dict[str, Any]]) -> bool:
    hot_cols = list(hot.get("columns") or [])
    hot_filters = list(hot.get("filters") or [])
    hot_ps = int(hot.get("page_size") or 100)
    for spec in warmup_queries:
        if (
            list(spec.get("columns") or []) == hot_cols
            and list(spec.get("filters") or []) == hot_filters
            and int(spec.get("page_size") or 100) == hot_ps
        ):
            return True
    return False


def _normalize_dataset_cache_metrics(metrics: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = metrics.get("dataset_cache_metrics")
    if raw is None and isinstance(metrics.get("cache_metrics"), dict):
        raw = metrics["cache_metrics"].get("dataset_cache_metrics")
    if isinstance(raw, list):
        return {
            str(item["dataset_id"]): item
            for item in raw
            if isinstance(item, dict) and item.get("dataset_id")
        }
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    return {}


def _collect_perf_findings(
    ds_id: str, ds_pol: dict[str, Any], stats: dict[str, Any], *, locale: str
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    reqs = int(stats.get("requests") or 0)
    hit_rate = float(stats.get("hit_rate_pct") or 0.0)
    bypasses = int(stats.get("bypasses") or 0)
    miss_p95 = stats.get("miss_p95_ms")
    if reqs >= 5 and hit_rate < 25.0:
        findings.append({
            "dataset_id": ds_id,
            "severity": "restricted",
            "finding": translate("data_apis.advisor_low_hit_rate", locale=locale, rate=hit_rate, reqs=reqs),
            "recommendation": translate("data_apis.advisor_low_hit_rate_rec", locale=locale),
        })
    if bypasses > 0:
        findings.append({
            "dataset_id": ds_id,
            "severity": "accent",
            "finding": translate("data_apis.advisor_oversized_bypass", locale=locale, bypasses=bypasses),
            "recommendation": translate("data_apis.advisor_oversized_bypass_rec", locale=locale),
        })
    if isinstance(miss_p95, int) and miss_p95 >= 500 and not ds_pol.get("warmup_enabled"):
        findings.append({
            "dataset_id": ds_id,
            "severity": "accent",
            "finding": translate("data_apis.advisor_slow_misses", locale=locale, p95=miss_p95),
            "recommendation": translate("data_apis.advisor_slow_misses_rec", locale=locale),
        })
    return findings


def _check_hot_queries_for_dataset(
    client: ConsoleBackendClient, ds_id: str, ds_pol: dict[str, Any], *, env_name: str, locale: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    hot_list = _safe_json_get(
        client,
        f"/api/v1/console/table-api/datasets/{ds_id}/cache/hot-queries",
        env_name=env_name,
        params={"limit": 5},
    )
    if not isinstance(hot_list, list):
        return None, None
    existing_warmups = list(ds_pol.get("warmup_queries") or [])
    for hot in hot_list:
        if hot.get("filters"):
            continue
        if not _is_pinned(hot, existing_warmups):
            finding = {
                "dataset_id": ds_id,
                "severity": "info",
                "finding": translate(
                    "data_apis.advisor_unpinned_hot",
                    locale=locale,
                    count=int(hot.get("count") or 0),
                    page_size=int(hot.get("page_size") or 100),
                ),
                "recommendation": translate("data_apis.advisor_unpinned_hot_rec", locale=locale),
            }
            return finding, {"dataset_id": ds_id, "policy": ds_pol, "hot": hot}
    return None, None


def _check_drift_for_dataset(
    client: ConsoleBackendClient, ds_id: str, ds_pol: dict[str, Any], *, env_name: str, locale: str
) -> dict[str, Any] | None:
    parts = ds_id.split(".")
    if len(parts) != 3:
        return None
    perms = _safe_json_get(
        client,
        f"/api/v1/console/dictionary/tables/{parts[0]}/{parts[1]}/{parts[2]}/permissions",
        env_name=env_name,
    )
    if not isinstance(perms, dict):
        return None
    cat_groups = [str(g) for g in (perms.get("select_principals") or [])]
    cur_groups = [str(g) for g in (ds_pol.get("allowed_entra_groups") or [])]
    mode = str(ds_pol.get("permission_mode") or "catalog_sync")
    if mode == "catalog_subset":
        added, removed = [], [g for g in cur_groups if g not in set(cat_groups)]
    else:
        added = [g for g in cat_groups if g not in set(cur_groups)]
        removed = [g for g in cur_groups if g not in set(cat_groups)]
    if not added and not removed:
        return None
    return {
        "dataset_id": ds_id,
        "severity": "accent",
        "finding": translate("data_apis.advisor_perm_drift", locale=locale, added=len(added), removed=len(removed)),
        "recommendation": translate("data_apis.advisor_perm_drift_rec", locale=locale),
    }


def _evaluate_recommendations(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    metrics: dict[str, Any],
    datasets: list[dict[str, Any]],
    locale: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    ds_by_id = {
        str(d.get("dataset_id") or f"{d.get('catalog_name')}.{d.get('schema_name')}.{d.get('table_name')}"): d
        for d in datasets
    }
    cache_stats = _normalize_dataset_cache_metrics(metrics)
    findings: list[dict[str, Any]] = []
    unpinned_actions: list[dict[str, Any]] = []
    drifted_datasets: list[str] = []

    drift_map = metrics.get("schema_drift_datasets") if isinstance(metrics.get("schema_drift_datasets"), dict) else {}
    for ds_id, ds_pol in ds_by_id.items():
        ds_stats = cache_stats.get(ds_id) or {}
        findings.extend(_collect_perf_findings(ds_id, ds_pol, ds_stats, locale=locale))
        if ds_stats.get("warmup_status") == "held_dq_failed":
            findings.append({
                "dataset_id": ds_id,
                "severity": "restricted",
                "finding": translate(
                    "data_apis.advisor_dq_held",
                    locale=locale,
                    dq_status=str(ds_stats.get("dq_status") or "FAIL"),
                ),
                "recommendation": translate("data_apis.advisor_dq_held_rec", locale=locale),
            })
        if ds_id in drift_map:
            missing_cols = ", ".join(drift_map[ds_id].get("missing_columns") or [])
            findings.append({
                "dataset_id": ds_id,
                "severity": "restricted",
                "finding": translate("data_apis.advisor_schema_drift", locale=locale, cols=missing_cols),
                "recommendation": translate("data_apis.advisor_schema_drift_rec", locale=locale),
            })
        hot_finding, hot_act = _check_hot_queries_for_dataset(client, ds_id, ds_pol, env_name=env_name, locale=locale)
        if hot_finding and hot_act:
            findings.append(hot_finding)
            unpinned_actions.append(hot_act)
        drift_finding = _check_drift_for_dataset(client, ds_id, ds_pol, env_name=env_name, locale=locale)
        if drift_finding:
            drifted_datasets.append(ds_id)
            findings.append(drift_finding)

    return findings, unpinned_actions, drifted_datasets


def render_cache_advisor(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    metrics: dict[str, Any],
    can_operate: bool,
    locale: str,
) -> None:
    """Render Cache Optimization Advisor recommendations and 1-click remediations."""
    render_section_header(translate("data_apis.advisor_title", locale=locale), level=3)
    datasets = _safe_json_get(client, "/api/v1/console/table-api/datasets", env_name=env_name)
    if not isinstance(datasets, list):
        datasets = []

    findings, unpinned_actions, drifted_datasets = _evaluate_recommendations(
        client,
        env_name=env_name,
        metrics=metrics,
        datasets=datasets,
        locale=locale,
    )
    if not findings:
        render_notice_strip(translate("data_apis.advisor_healthy", locale=locale), icon="check", badge="OK", badge_variant="granted")
        return

    render_editorial_table(
        [
            translate("data_apis.advisor_col_dataset", locale=locale),
            translate("data_apis.advisor_col_finding", locale=locale),
            translate("data_apis.advisor_col_recommendation", locale=locale),
        ],
        [
            [
                {"text": item["dataset_id"], "mono": True},
                {"badge": (item["finding"], item["severity"])},
                item["recommendation"],
            ]
            for item in findings
        ],
        caption=translate("data_apis.advisor_title", locale=locale),
    )

    if drifted_datasets and st.button(
        translate("data_apis.sync_permissions_btn", locale=locale),
        disabled=not can_operate,
        type="primary",
        key="cache_advisor_sync_perms_btn",
    ):
        resp = client.request(
            "POST",
            "/api/v1/console/table-api/datasets/sync-permissions",
            params={"env": env_name},
            json_body={"dataset_ids": drifted_datasets, "dry_run": False},
            target_env=env_name,
            idempotency_key=str(uuid.uuid4()),
        )
        if resp.status_code < 400:
            body = resp.json().get("downstream_result") or {}
            st.success(
                translate(
                    "data_apis.sync_permissions_done",
                    locale=locale,
                    changed=int(body.get("datasets_changed") or len(drifted_datasets)),
                )
            )
            st.rerun()
        else:
            st.error(translate("governance.action_error", locale=locale, detail=_extract_error(resp)))

    for idx, act in enumerate(unpinned_actions[:3]):
        ds_id = act["dataset_id"]
        if st.button(
            translate("data_apis.advisor_pin_hot_btn", locale=locale, dataset_id=ds_id),
            disabled=not can_operate,
            key=f"cache_advisor_pin_{idx}_{ds_id}",
        ):
            hot = act["hot"]
            existing = list(act["policy"].get("warmup_queries") or [])
            new_spec = {
                "name": f"hot-{hot.get('shape_id') or idx}",
                "columns": list(hot.get("columns") or []) or None,
                "filters": list(hot.get("filters") or []),
                "page_size": int(hot.get("page_size") or 100),
                "max_pages": 1,
            }
            existing.append(new_spec)
            resp = client.request(
                "PUT",
                f"/api/v1/console/table-api/datasets/{ds_id}",
                params={"env": env_name},
                json_body={"warmup_enabled": True, "warmup_queries": existing[:20]},
                target_env=env_name,
                idempotency_key=str(uuid.uuid4()),
            )
            if resp.status_code < 400:
                st.success(translate("data_apis.advisor_pin_done", locale=locale, dataset_id=ds_id))
                st.rerun()
            else:
                st.error(translate("governance.action_error", locale=locale, detail=_extract_error(resp)))


_PREFLIGHT_BADGES = {"pass": "granted", "warn": "accent", "fail": "restricted", "skip": "default"}


def render_preflight_summary(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    dataset_id: str,
    locale: str,
) -> None:
    """Execute and display structured preflight checks for one dataset API."""
    resp = client.request(
        "POST",
        f"/api/v1/console/table-api/datasets/{dataset_id}/preflight",
        params={"env": env_name},
        json_body={"dry_run": True},
        target_env=env_name,
        idempotency_key=str(uuid.uuid4()),
    )
    if resp.status_code >= 400:
        st.error(translate("governance.action_error", locale=locale, detail=_extract_error(resp)))
        return
    body = resp.json()
    report = body.get("downstream_result") if isinstance(body.get("downstream_result"), dict) else body
    overall = str(report.get("overall_status") or "pass")
    st.session_state["data_apis_last_preflight"] = report
    banner_key = (
        "data_apis.preflight_pass"
        if overall == "pass"
        else ("data_apis.preflight_warn" if overall == "warn" else "data_apis.preflight_fail")
    )
    render_notice_strip(
        translate(banner_key, locale=locale),
        icon="check" if overall == "pass" else "warning",
        badge=overall.upper(),
        badge_variant=_PREFLIGHT_BADGES.get(overall, "default"),
    )
    checks = report.get("checks") or []
    if checks:
        render_editorial_table(
            [
                translate("data_apis.preflight_col_check", locale=locale),
                translate("data_apis.preflight_col_status", locale=locale),
                translate("data_apis.preflight_col_detail", locale=locale),
            ],
            [
                [
                    {"text": str(c.get("name", "")), "mono": True},
                    {"badge": (str(c.get("status", "")).upper(), _PREFLIGHT_BADGES.get(str(c.get("status", "")), "default"))},
                    str(c.get("detail", "")),
                ]
                for c in checks
            ],
            caption=translate("data_apis.preflight_title", locale=locale, dataset_id=dataset_id),
        )
