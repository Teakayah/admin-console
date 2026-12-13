"""Shared curation controls, Try Query sandbox, and handoff snippet UI widgets."""
from __future__ import annotations

import json
from typing import Any

import streamlit as st
from platform_core.table_api_client import build_consumer_snippets
from platform_ui.components import render_editorial_table, render_section_header

from src.ui.client import ConsoleBackendClient, translate


def build_handoff_snippets(
    dataset_id: str,
    *,
    columns: list[str],
    api_base_url: str = "${TABLE_DATA_API_BASE_URL}",
) -> dict[str, str]:
    """Return endpoint URLs plus copyable delegated curl, workload Python, and post-ETL snippets."""
    parts = dataset_id.split(".", 2)
    cat, sch, tbl = parts if len(parts) == 3 else ("<catalog>", "<schema>", "<table>")
    base = api_base_url.rstrip("/")
    sample_cols = columns[:4] or ["id"]
    shared = build_consumer_snippets(
        {
            "catalog_name": cat,
            "schema_name": sch,
            "table_name": tbl,
            "allowed_columns": sample_cols,
        },
        api_base_url=base,
    )
    query_url = shared["query_url"]
    cols_json = ", ".join(f'"{c}"' for c in sample_cols)
    curl = (
        f'curl -X POST "{query_url}" \\\n'
        '  -H "Authorization: Bearer ${TABLE_DATA_DELEGATED_TOKEN}" \\\n'
        '  -H "Ocp-Apim-Subscription-Key: ${TABLE_DATA_APIM_SUBSCRIPTION_KEY}" \\\n'
        "  -H 'Content-Type: application/json' \\\n"
        f"  -d '{{\"columns\":[{cols_json}],\"page_size\":100}}'"
    )
    py_snippet = (
        "import os, httpx\n"
        "from azure.identity import ManagedIdentityCredential\n\n"
        "token = ManagedIdentityCredential(client_id=os.getenv('AZURE_CLIENT_ID')).get_token(\n"
        "    os.environ['TABLE_DATA_WORKLOAD_SCOPE']\n"
        ").token\n"
        "resp = httpx.post(\n"
        f"    '{query_url}',\n"
        "    headers={'Authorization': f'Bearer {token}'},\n"
        f"    json={{'columns': {sample_cols!r}, 'page_size': 100}},\n"
        "    timeout=30,\n"
        ")\n"
        "print('X-Cache:', resp.headers.get('X-Cache'), resp.json())\n"
    )
    agg_url = f"{base}/api/v1/tables/{cat}/{sch}/{tbl}/aggregate"
    webhook = (
        f'curl -X POST "{base}/api/v1/admin/cache/refresh" \\\n'
        '  -H "Authorization: Bearer ${TABLE_DATA_ADMIN_TOKEN}" \\\n'
        '  -H "X-Target-Environment: ${ENVIRONMENT}" \\\n'
        '  -H "Idempotency-Key: daily-$(date +%Y-%m-%d)" \\\n'
        "  -H 'Content-Type: application/json' \\\n"
        f"  -d '{{\"dataset_ids\":[\"{dataset_id}\"],\"trigger\":\"daily_etl\"}}'"
    )
    return {
        "endpoint": query_url,
        "schema_endpoint": shared["schema_url"],
        "aggregate_endpoint": agg_url,
        "curl": curl,
        "python": py_snippet,
        "webhook": webhook,
    }


def _parse_json_list_field(raw: str, *, locale: str) -> list[dict[str, Any]]:
    text = raw.strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except ValueError:
        st.warning(translate("data_apis.invalid_curation_json", locale=locale))
        return []
    if not isinstance(parsed, list):
        st.warning(translate("data_apis.invalid_curation_json", locale=locale))
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _render_curation_toggles(cur: dict[str, Any], *, key_prefix: str, locale: str) -> tuple[bool, bool, bool, bool]:
    b1, b2, b3, b4 = st.columns(4)
    return (
        b1.checkbox(
            translate("data_apis.require_dq_pass_label", locale=locale),
            value=bool(cur.get("require_dq_pass", False)),
            key=f"{key_prefix}_req_dq",
        ),
        b2.checkbox(
            translate("data_apis.allow_pk_label", locale=locale),
            value=bool(cur.get("allow_pk_lookup", False)),
            key=f"{key_prefix}_allow_pk",
        ),
        b3.checkbox(
            translate("data_apis.allow_sorting_label", locale=locale),
            value=True if cur.get("allow_sorting") is None else bool(cur.get("allow_sorting")),
            key=f"{key_prefix}_allow_sort",
        ),
        b4.checkbox(
            translate("data_apis.allow_agg_label", locale=locale),
            value=bool(cur.get("allow_aggregates", False)),
            key=f"{key_prefix}_allow_agg",
        ),
    )


def render_curation_controls(
    available_columns: list[str],
    *,
    existing: dict[str, Any] | None = None,
    key_prefix: str,
    locale: str,
) -> dict[str, Any]:
    """Render shared dataset curation, PK/aggregate/sort capability, and lifecycle inputs."""
    cur = existing or {}
    st.markdown(f"**{translate('data_apis.curation_section', locale=locale)}**")
    r1, r2, r3 = st.columns(3)
    with r1:
        q_modes = ["flexible", "curated_presets_only"]
        cur_mode = str(cur.get("query_mode") or "flexible")
        query_mode = st.selectbox(
            translate("data_apis.query_mode_label", locale=locale),
            options=q_modes,
            index=q_modes.index(cur_mode) if cur_mode in q_modes else 0,
            format_func=lambda m: translate(f"data_apis.query_mode_{m}", locale=locale),
            key=f"{key_prefix}_query_mode",
        )
    with r2:
        pk_options = ["", *available_columns]
        cur_pk = str(cur.get("primary_key_column") or "")
        if cur_pk and cur_pk not in pk_options:
            pk_options.append(cur_pk)
        pk_col = st.selectbox(
            translate("data_apis.pk_col_label", locale=locale),
            options=pk_options,
            index=pk_options.index(cur_pk) if cur_pk in pk_options else 0,
            format_func=lambda v: v or translate("common.none", locale=locale),
            key=f"{key_prefix}_pk_col",
        )
    with r3:
        dep_opts = ["active", "deprecated"]
        cur_dep = str(cur.get("deprecation_status") or "active")
        deprecation_status = st.selectbox(
            translate("data_apis.deprecation_label", locale=locale),
            options=dep_opts,
            index=dep_opts.index(cur_dep) if cur_dep in dep_opts else 0,
            key=f"{key_prefix}_deprecation",
        )

    require_dq_pass, allow_pk_lookup, allow_sorting, allow_aggregates = _render_curation_toggles(
        cur, key_prefix=key_prefix, locale=locale
    )

    s1, s2 = st.columns(2)
    with s1:
        default_sort = [c for c in (cur.get("sortable_columns") or []) if c in available_columns]
        sortable_columns = st.multiselect(
            translate("data_apis.sortable_cols_label", locale=locale),
            options=available_columns,
            default=default_sort,
            key=f"{key_prefix}_sortable_cols",
        )
    with s2:
        sunset_at = st.text_input(
            translate("data_apis.sunset_label", locale=locale),
            value=str(cur.get("sunset_at") or ""),
            key=f"{key_prefix}_sunset",
        ).strip()

    with st.expander(translate("data_apis.advanced_curation_json", locale=locale), expanded=False):
        raw_forced = st.text_area(
            translate("data_apis.forced_filters_json_label", locale=locale),
            value=json.dumps(cur.get("forced_filters") or []),
            key=f"{key_prefix}_forced_json",
            height=70,
        )
        raw_presets = st.text_area(
            translate("data_apis.curated_presets_json_label", locale=locale),
            value=json.dumps(cur.get("curated_presets") or []),
            key=f"{key_prefix}_presets_json",
            height=90,
        )

    return {
        "query_mode": query_mode,
        "primary_key_column": pk_col or None,
        "allow_pk_lookup": bool(allow_pk_lookup),
        "sortable_columns": list(sortable_columns),
        "allow_sorting": bool(allow_sorting),
        "allow_aggregates": bool(allow_aggregates),
        "require_dq_pass": bool(require_dq_pass),
        "deprecation_status": deprecation_status,
        "sunset_at": sunset_at or None,
        "forced_filters": _parse_json_list_field(raw_forced, locale=locale),
        "curated_presets": _parse_json_list_field(raw_presets, locale=locale),
    }


def render_try_query_sandbox(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    dataset_id: str,
    columns: list[str],
    locale: str,
    key_prefix: str = "try",
) -> None:
    """Interactive LIMIT 5 sample query runner for Steward / Approver verification."""
    with st.container(border=True, key=f"{key_prefix}_sandbox_card"):
        st.markdown(f"**{translate('data_apis.try_query_title', locale=locale)}** · `{dataset_id}`")
        c1, c2, c3 = st.columns([3, 2, 1])
        with c1:
            sample_cols = st.multiselect(
                translate("data_apis.try_query_cols", locale=locale),
                options=columns or ["id"],
                default=(columns or ["id"])[:4],
                key=f"{key_prefix}_cols",
            )
        with c2:
            preset_name = st.text_input(
                translate("data_apis.try_query_preset", locale=locale),
                value="",
                key=f"{key_prefix}_preset",
            ).strip()
        with c3:
            limit = int(
                st.number_input(
                    translate("data_apis.try_query_limit", locale=locale),
                    min_value=1,
                    max_value=5,
                    value=5,
                    key=f"{key_prefix}_limit",
                )
            )
        if st.button(translate("data_apis.try_query_run", locale=locale), type="primary", key=f"{key_prefix}_run_btn"):
            body: dict[str, Any] = {"columns": sample_cols or columns[:4], "page_size": limit}
            if preset_name:
                body["preset_name"] = preset_name
            resp = client.request(
                "POST",
                f"/api/v1/console/table-api/datasets/{dataset_id}/try-query",
                params={"env": env_name},
                json_body=body,
            )
            if resp.status_code >= 400:
                try:
                    detail = resp.json().get("detail")
                except Exception:
                    detail = f"HTTP {resp.status_code}"
                st.error(translate("governance.action_error", locale=locale, detail=detail))
            else:
                st.session_state[f"{key_prefix}_last_result"] = resp.json()

        result = st.session_state.get(f"{key_prefix}_last_result")
        if isinstance(result, dict):
            st.caption(
                translate(
                    "data_apis.try_query_meta",
                    locale=locale,
                    cache=result.get("x_cache", "BYPASS"),
                    ms=result.get("latency_ms", 0),
                    freshness=result.get("x_data_freshness") or translate("common.none", locale=locale),
                    etag=result.get("etag") or translate("common.none", locale=locale),
                )
            )
            if result.get("masked_columns"):
                st.caption(
                    translate("data_apis.try_query_masks", locale=locale, cols=", ".join(result["masked_columns"]))
                )
            if result.get("applied_row_filters"):
                st.caption(
                    translate("data_apis.try_query_rls", locale=locale, rls=json.dumps(result["applied_row_filters"]))
                )
            res_cols = list(result.get("columns") or sample_cols or [])
            rows = list(result.get("rows") or [])
            if res_cols and rows:
                render_editorial_table(
                    res_cols,
                    [[str(r.get(col, "")) for col in res_cols] for r in rows],
                    caption=f"{dataset_id} (LIMIT {limit})",
                )


def render_handoff_card(
    dataset_id: str,
    *,
    columns: list[str],
    docs_url: str | None,
    locale: str,
) -> None:
    """Render ready-to-use consumer & post-ETL snippets for ``dataset_id``."""
    snippets = build_handoff_snippets(dataset_id, columns=columns)
    render_section_header(translate("data_apis.handoff_title", locale=locale), subtitle=dataset_id, level=3)
    st.caption(f"{translate('data_apis.endpoint_label', locale=locale)}: `{snippets['endpoint']}`")
    if docs_url and str(docs_url).startswith(("http://", "https://")):
        st.link_button(translate("governance.open_swagger", locale=locale), str(docs_url))
    st.caption(translate("data_apis.snippet_curl", locale=locale))
    st.code(snippets["curl"], language="bash")
    st.caption(translate("data_apis.snippet_python", locale=locale))
    st.code(snippets["python"], language="python")
    st.caption(translate("data_apis.snippet_webhook", locale=locale))
    st.code(snippets["webhook"], language="bash")
