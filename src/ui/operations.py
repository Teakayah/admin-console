"""Operations panel: sync triggers, DLQ inspection/retry, groups-cache flush, export cancel."""
from __future__ import annotations

import uuid
from typing import Any, Optional

import streamlit as st
from platform_ui.chrome import render_confirmation_modal

from src.ui.client import ConsoleBackendClient, translate


def _format_api_error(resp) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and "detail" in data:
            return str(data["detail"])
        return str(data)
    except Exception:
        return f"HTTP {resp.status_code}"


def _queue_confirmation(
    *,
    action_id: str,
    label: str,
    method: str,
    path: str,
    env_name: str,
    idempotency_key: str,
    payload: Optional[dict[str, Any]] = None,
) -> None:
    st.session_state["ops_pending_confirm"] = {
        "action_id": action_id,
        "label": label,
        "method": method,
        "path": path,
        "env": env_name,
        "idempotency_key": idempotency_key,
        "payload": payload,
    }


def _execute_pending(
    client: ConsoleBackendClient,
    pending: dict[str, Any],
    *,
    locale: str,
) -> None:
    idem = (pending.get("idempotency_key") or "").strip() or str(uuid.uuid4())
    resp = client.request(
        pending["method"],
        pending["path"],
        params={"env": pending["env"]},
        json_body=pending.get("payload"),
        target_env=pending["env"],
        idempotency_key=idem,
    )
    if resp.status_code >= 400:
        st.session_state["ops_feedback"] = (
            "error",
            translate("operations.dispatch_error", locale=locale, detail=_format_api_error(resp)),
        )
        return
    data = resp.json()
    cid = data.get("correlation_id", "")
    if data.get("idempotent_replay"):
        msg = translate("operations.dispatch_replay", locale=locale, cid=cid)
    else:
        msg = translate(
            "operations.dispatch_success",
            locale=locale,
            status=data.get("outcome", "success"),
            cid=cid,
        )
    st.session_state["ops_feedback"] = ("success", msg)


def render_operations_panel(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    can_operate: bool,
    primary_role: str,
    locale: str = "en",
) -> None:
    """Render Service Operations panel with confirmation flow and safe idempotent retry."""
    st.caption(translate("operations.subtitle", locale=locale, env=env_name))

    feedback = st.session_state.pop("ops_feedback", None)
    if feedback:
        kind, msg = feedback
        if kind == "success":
            st.success(msg)
        else:
            st.error(msg)

    if not can_operate:
        st.info(
            translate(
                "operations.read_only_notice",
                locale=locale,
                role=translate(f"roles.{primary_role}", locale=locale),
            )
        )

    idem_key = st.text_input(
        translate("operations.idempotency_label", locale=locale),
        placeholder=translate("operations.idempotency_placeholder", locale=locale),
        key="ops_idempotency_key",
    )

    pending = st.session_state.get("ops_pending_confirm")
    if pending:
        decision = render_confirmation_modal(
            title=translate("modal.confirm_title", locale=locale),
            message=(
                f"{translate('modal.confirm_env', locale=locale)}: {pending['env']} | "
                f"{translate('modal.confirm_action', locale=locale)}: {pending['label']} — "
                f"{translate('modal.confirm_warning', locale=locale)}"
            ),
            locale=locale,
            key_prefix="ops_confirm",
        )
        if decision == "confirm":
            st.session_state.pop("ops_pending_confirm", None)
            _execute_pending(client, pending, locale=locale)
            st.rerun()
        elif decision == "cancel":
            st.session_state.pop("ops_pending_confirm", None)
            st.rerun()

    c1, c2 = st.columns(2)
    with c1, st.container(key="admin_operation_portal"):
        st.header(translate("operations.portal_card_title", locale=locale), anchor=False)
        st.caption(translate("operations.portal_card_desc", locale=locale))
        if st.button(
            translate("operations.trigger_pbi_sync", locale=locale),
            key="ops_pbi_sync_btn",
            disabled=not can_operate,
        ):
            _queue_confirmation(
                action_id="portal.pbi_sync",
                label=translate("operations.trigger_pbi_sync", locale=locale),
                method="POST",
                path="/api/v1/console/actions/portal/pbi-sync",
                env_name=env_name,
                idempotency_key=idem_key,
            )
            st.rerun()

    with c2, st.container(key="admin_operation_dictionary"):
        st.header(translate("operations.dict_card_title", locale=locale), anchor=False)
        st.caption(translate("operations.dict_card_desc", locale=locale))
        b1, b2 = st.columns(2)
        with b1:
            if st.button(
                translate("operations.trigger_dict_sync", locale=locale),
                key="ops_dict_sync_btn",
                disabled=not can_operate,
            ):
                _queue_confirmation(
                    action_id="dictionary.sync_trigger",
                    label=translate("operations.trigger_dict_sync", locale=locale),
                    method="POST",
                    path="/api/v1/console/actions/dictionary/sync",
                    env_name=env_name,
                    idempotency_key=idem_key,
                )
                st.rerun()
        with b2:
            if st.button(
                translate("operations.flush_groups_cache", locale=locale),
                key="ops_flush_groups_btn",
                disabled=not can_operate,
            ):
                _queue_confirmation(
                    action_id="dictionary.groups_cache_flush",
                    label=translate("operations.flush_groups_cache", locale=locale),
                    method="POST",
                    path="/api/v1/console/actions/dictionary/groups-cache/flush",
                    env_name=env_name,
                    idempotency_key=idem_key,
                )
                st.rerun()

        retry_job_id = st.text_input(
            translate("operations.retry_job_label", locale=locale),
            placeholder=translate("operations.retry_job_placeholder", locale=locale),
            key="ops_retry_job_id",
        )
        if st.button(
            translate("operations.retry_dict_sync", locale=locale),
            key="ops_retry_job_btn",
            disabled=(not can_operate) or (not retry_job_id.strip()),
        ):
            clean_job = retry_job_id.strip()
            _queue_confirmation(
                action_id="dictionary.sync_retry",
                label=f"{translate('operations.retry_dict_sync', locale=locale)} ({clean_job})",
                method="POST",
                path=f"/api/v1/console/actions/dictionary/sync/retry/{clean_job}",
                env_name=env_name,
                idempotency_key=idem_key,
            )
            st.rerun()

    st.divider()
    st.header(translate("operations.exports_card_title", locale=locale), anchor=False)
    st.caption(translate("operations.exports_card_desc", locale=locale))
    if st.button(translate("operations.refresh_exports", locale=locale), key="ops_refresh_exports"):
        pass
    exp_resp = client.request("GET", "/api/v1/console/table-api/exports", params={"env": env_name})
    if exp_resp.status_code == 200:
        exports = exp_resp.json()
        if isinstance(exports, dict):
            exports = exports.get("exports", [])
        if not exports:
            st.caption(translate("operations.no_exports", locale=locale))
        else:
            for exp in exports:
                job_id = str(exp.get("job_id") or "")
                ecol1, ecol2, ecol3, ecol4 = st.columns([2, 3, 2, 2])
                ecol1.text(job_id)
                ecol2.text(str(exp.get("table_full_name") or ""))
                ecol3.text(f"{exp.get('status', '')} ({exp.get('caller_email', '')})")
                with ecol4:
                    if st.button(
                        translate("operations.cancel_export", locale=locale),
                        key=f"ops_cancel_exp_{job_id}",
                        disabled=not can_operate,
                    ):
                        _queue_confirmation(
                            action_id="table_api.export_cancel",
                            label=f"{translate('operations.cancel_export', locale=locale)} ({job_id})",
                            method="POST",
                            path=f"/api/v1/console/actions/table-api/exports/{job_id}/cancel",
                            env_name=env_name,
                            idempotency_key=idem_key,
                        )
                        st.rerun()
    else:
        st.warning(_format_api_error(exp_resp))

    st.divider()
    st.header(translate("operations.dlq_card_title", locale=locale), anchor=False)
    st.caption(translate("operations.dlq_card_desc", locale=locale))
    if st.button(translate("operations.dlq_refresh", locale=locale), key="ops_refresh_dlq"):
        pass
    dlq_resp = client.request("GET", "/api/v1/console/dlq", params={"env": env_name})
    if dlq_resp.status_code == 200:
        dlq_entries = dlq_resp.json().get("entries", [])
        if not dlq_entries:
            st.caption(translate("operations.dlq_empty", locale=locale))
        else:
            for entry in dlq_entries:
                dlq_id = str(entry.get("dlq_id") or "")
                d1, d2, d3, d4 = st.columns([2, 2, 4, 2])
                d1.text(dlq_id)
                d2.text(f"{entry.get('table', '')}:{entry.get('pk_value', '')}")
                d3.text(str(entry.get("error") or ""))
                with d4:
                    if st.button(
                        translate("operations.dlq_retry_btn", locale=locale),
                        key=f"ops_retry_dlq_{dlq_id}",
                        disabled=not can_operate,
                    ):
                        _queue_confirmation(
                            action_id="outbox.dlq_retry",
                            label=f"{translate('operations.dlq_retry_btn', locale=locale)} ({dlq_id})",
                            method="POST",
                            path=f"/api/v1/console/actions/dlq/{dlq_id}/retry",
                            env_name=env_name,
                            idempotency_key=idem_key,
                        )
                        st.rerun()
    else:
        st.warning(_format_api_error(dlq_resp))
