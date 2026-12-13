"""Client onboarding inside the Table API publishing wizard."""

from __future__ import annotations

import json
import shlex
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import uuid4

import streamlit as st
from platform_ui.components import render_notice_strip, render_section_header

from src.ui.client import ConsoleBackendClient, translate

_PATH = "/api/v1/console/table-api/client-onboarding"


def _https_url(value: Any) -> str:
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return ""
    try:
        parsed = urlsplit(value)
        valid = parsed.scheme == "https" and parsed.hostname and not any(
            (parsed.username, parsed.password, parsed.fragment, parsed.query)
        )
    except ValueError:
        return ""
    if not valid:
        return ""
    return value.rstrip("/")


def build_client_example(dataset_id: str, columns: list[str], gateway_url: str, identity_type: str) -> tuple[str, str]:
    """Build a read-only smoke query from the approved policy and a response example without data."""
    dataset_path = "/".join(quote(part, safe="") for part in dataset_id.split("."))
    suffix = f"/api/v1/tables/{dataset_path}/query"
    base = _https_url(gateway_url)
    url = shlex.quote(base + suffix) if base else f'"${{TABLE_DATA_API_BASE_URL}}{suffix}"'
    body = json.dumps({"columns": columns, "page_size": 1}, separators=(",", ":"))
    token = "TABLE_DATA_WORKLOAD_TOKEN" if identity_type == "workload" else "TABLE_DATA_DELEGATED_TOKEN"
    curl = (
        f"curl --include --request POST {url} \\\n"
        f'  --header "Authorization: Bearer ${{{token}}}" \\\n'
        '  --header "Ocp-Apim-Subscription-Key: ${TABLE_DATA_APIM_SUBSCRIPTION_KEY}" \\\n'
        "  --header 'Content-Type: application/json' \\\n"
        f"  --data {shlex.quote(body)}"
    )
    example = json.dumps({
        "query_id": "example-statement", "table": dataset_id, "snapshot_id": "example-snapshot",
        "columns": columns, "rows": [], "row_count": 0, "page_size": 1, "has_more": False,
        "next_cursor": None, "masked_columns": [], "applied_row_filters": {},
    }, indent=2)
    return curl, example


def _new_draft(client, *, env_name, datasets, workloads, locale, key):
    def t(label, **kwargs):
        return translate(f"client_onboarding.{label}", locale=locale, **kwargs)

    options = {str(dataset["dataset_id"]): dataset for dataset in datasets if dataset.get("dataset_id")}
    dataset_id = st.selectbox(t("dataset"), options=list(options), key=f"{key}_dataset")
    if not dataset_id:
        return
    policy = options[dataset_id]
    kind = st.selectbox(t("identity"), ("delegated", "workload"), format_func=t, key=f"{key}_identity")
    group_ids = [group for group in (policy.get("allowed_entra_groups") or []) if group != "SELECT_ALL_USERS"]
    registered = {w["entra_app_id"]: w for w in workloads if w.get("entra_app_id") and w.get("status") == "active"}
    columns = policy.get("allowed_columns") or []
    with st.form(f"{key}_{dataset_id}_form"):
        name = st.text_input(t("client"), max_chars=120)
        projection = st.multiselect(t("columns"), columns, default=columns[:4], max_selections=100)
        group_id = st.selectbox(t("group"), group_ids) if kind == "delegated" else None
        app_id = st.selectbox(
            t("workload_app"), list(registered), format_func=lambda app: registered[app].get("name", app),
        ) if kind == "workload" else None
        allowed_oid = st.text_input(t("allowed_oid"), max_chars=128).strip()
        denied_oid = st.text_input(t("denied_oid"), max_chars=128).strip()
        limit = st.number_input(t("quota_plan"), min_value=0, max_value=100, value=0)
        pending_key = f"{key}_save_key"
        if st.form_submit_button(t("save"), disabled=not (group_ids if kind == "delegated" else registered)):
            if not projection:
                st.error(t("columns_missing"))
                return
            response = client.request(
                "POST", _PATH, params={"env": env_name}, target_env=env_name,
                idempotency_key=st.session_state.setdefault(pending_key, str(uuid4())),
                json_body={"dataset_id": dataset_id, "client_name": name.strip(), "identity_type": kind,
                           "allowed_caller_oid": allowed_oid, "denied_caller_oid": denied_oid,
                           "group_id": group_id, "workload_app_id": app_id, "query_limit": limit or None,
                           "columns": projection},
            )
            if response.status_code == 201:
                st.session_state.pop(pending_key, None)
                st.session_state[f"{key}_resume"] = response.json()["id"]
                st.rerun()
            st.error(t("save_failed", status=response.status_code))


def _render_quickstart(client, *, env_name, draft, locale):
    response = client.request("GET", "/api/v1/console/table-api/onboarding", params={"env": env_name})
    meta = response.json() if response.status_code == 200 else {}
    gateway = _https_url(meta.get("gateway_url"))
    contract = _https_url(meta.get("consumer_openapi_url"))

    def t(label, **kwargs):
        return translate(f"client_onboarding.{label}", locale=locale, **kwargs)

    st.markdown(f"**{t('quickstart')}**")
    st.caption(f"{t('dataset')} · {draft['dataset_id']}")
    if not gateway or not contract:
        st.info(t("gateway_missing"))
    if contract:
        st.link_button(t("openapi"), contract)
    auth = meta.get("entra_auth") or {}
    if draft["identity_type"] == "workload":
        st.caption(t("workload_help", scope=auth.get("workload_token_scope") or "<API_SCOPE_URI>/.default"))
    else:
        st.caption(t("delegated_help", scope=auth.get("delegated_scope") or "<API_SCOPE_URI>/TableData.Read"))
    curl, example = build_client_example(draft["dataset_id"], draft["columns"], gateway, draft["identity_type"])
    st.code(curl, language="bash")
    with st.expander(t("example")):
        st.code(example, language="json")


def render_client_onboarding(
    client: ConsoleBackendClient, *, env_name: str, datasets: list[dict[str, Any]],
    workloads: list[dict[str, Any]], locale: str,
) -> None:
    def t(label, **kwargs):
        return translate(f"client_onboarding.{label}", locale=locale, **kwargs)

    key = f"client_onboarding_{env_name}"
    render_section_header(t("title"), level=3)
    response = client.request("GET", _PATH, params={"env": env_name})
    if response.status_code != 200 or not isinstance(payload := response.json(), list):
        st.error(t("load_failed"))
        return
    drafts = {draft["id"]: draft for draft in payload}
    if saved := st.session_state.pop(f"{key}_resume", None):
        st.session_state[f"{key}_select"] = saved
    selected = st.selectbox(
        t("resume"), ["", *drafts], key=f"{key}_select",
        format_func=lambda item: f"{drafts[item]['client_name']} · {drafts[item]['dataset_id']}" if item else t("new"),
    )
    if not selected:
        _new_draft(client, env_name=env_name, datasets=datasets, workloads=workloads, locale=locale, key=key)
        return

    draft = drafts[selected]
    policy = next((row for row in datasets if row.get("dataset_id") == draft["dataset_id"]), {})
    approved = policy.get("approval_status", policy.get("status")) == "approved"
    if draft["identity_type"] == "delegated":
        bound = draft["group_id"] in (policy.get("allowed_entra_groups") or [])
    else:
        bound = any(w.get("entra_app_id") == draft["workload_app_id"] and w.get("status") == "active"
                    and (draft["dataset_id"] in w.get("allowed_datasets", []) or "*" in w.get("allowed_datasets", []))
                    for w in workloads)
    st.caption(t("approval_ready" if approved else "approval_pending"))
    st.caption(t("binding_ready" if bound else "binding_pending"))
    if draft["query_limit"]:
        oid = draft["allowed_caller_oid"]
        path = "/api/v1/console/table-api/quotas"
        quota = client.request("GET", path, params={"env": env_name, "scope": oid})
        active_quota = quota.json() if quota.status_code == 200 else {}
        applied = active_quota.get("scope") == oid and active_quota.get("max_concurrent_queries") == draft["query_limit"]
        st.caption(t("quota_applied" if applied else "quota_summary", limit=draft["query_limit"]))
        if not applied and st.button(t("apply_quota"), disabled=not (approved and bound), key=f"{key}_{selected}_apply_quota"):
            st.session_state["data_apis_pending_confirm"] = {
                "label": t("apply_quota"), "method": "PUT", "path": path,
                "payload": {"scope": oid, "max_concurrent_queries_per_caller": draft["query_limit"]},
            }
            st.rerun()

    if not approved or not bound:
        return
    if not set(draft["columns"]).issubset(policy.get("allowed_columns") or []):
        st.warning(t("columns_changed"))
        return
    _render_quickstart(client, env_name=env_name, draft=draft, locale=locale)
    verification = draft.get("verification", {})
    if (verification.get("verified") and verification.get("allowed", {}).get("policy_updated_at") == policy.get("updated_at")):
        render_notice_strip(t("verified"), icon="check", badge_variant="granted")
    st.caption(t("verify_help"))
    with st.form(f"{key}_{selected}_verify"):
        allowed = st.text_input(t("allowed_correlation"), max_chars=128).strip()
        denied = st.text_input(t("denied_correlation"), max_chars=128).strip()
        if st.form_submit_button(t("verify")):
            result = client.request(
                "POST", f"{_PATH}/{selected}/verify", params={"env": env_name}, target_env=env_name,
                json_body={"allowed_correlation_id": allowed, "denied_correlation_id": denied},
            )
            if result.status_code == 200:
                evidence = result.json()
                if evidence["verified"]:
                    st.success(t("verified"))
                for outcome in ("allowed", "denied"):
                    finding = evidence[outcome]
                    message = t(f"evidence_{finding['status']}")
                    if finding.get("stage"):
                        message += f" · {t('stage_' + finding['stage'])} (HTTP {finding['http_status']})"
                    st.write(f"{t(outcome)} · {message}")
            else:
                st.error(t("verify_failed", status=result.status_code))
