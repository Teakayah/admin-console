"""Branding Studio panel: preview, WCAG contrast status, publish, restore, reset."""
from __future__ import annotations

import logging
import uuid
from typing import Any

import streamlit as st
from platform_ui.chrome import build_brand_logo_html, render_confirmation_modal
from platform_ui.components import build_brand_preview_card_html
from platform_ui.tokens import MAX_LOGO_BYTES, contrast_ratio, validate_logo_bytes, validate_palette_contrast

from src.config import DEFAULT_BRAND_PROFILE, DEFAULT_DARK_TOKENS, DEFAULT_LIGHT_TOKENS
from src.ui.client import ConsoleBackendClient, translate

logger = logging.getLogger(__name__)
_ADDITIONAL_TOKENS = ("paper_deep", "ink_60", "ink_40", "border_control", "accent_ink")


def _extract_error(resp) -> str:
    try:
        data = resp.json()
        return str(data.get("detail") or data)
    except Exception:
        return f"HTTP {resp.status_code}"


def _render_brand_samples(profile: dict[str, Any], *, locale: str) -> None:
    """Show validated light and dark color samples using the shared logo renderer."""
    logo = build_brand_logo_html(profile, locale=locale)
    for column, mode in zip(st.columns(2), ("light", "dark"), strict=True):
        column.html(
            build_brand_preview_card_html(
                str(profile["company_name"]),
                profile[f"{mode}_tokens"],
                mode_label=translate(f"app.theme_{mode}", locale=locale),
                logo_html=logo,
                card_class="admin-brand-sample",
            )
        )


def _sync_brand_editor_state(env_name: str, active_brand: dict[str, Any]) -> None:
    editor_identity = (env_name, active_brand.get("version"))
    if st.session_state.get("brand_editor_identity") == editor_identity:
        return
    for key in (
        "brand_company_name", "brand_logo_url", "brand_logo_alt_en", "brand_logo_alt_fr",
        "brand_default_theme", "brand_logo_preview", "brand_uploaded_logo",
    ):
        st.session_state.pop(key, None)
    for mode in ("light", "dark"):
        for token in ("paper", "ink", "accent", *_ADDITIONAL_TOKENS):
            st.session_state.pop(f"brand_{mode}_{token}", None)
    st.session_state["brand_editor_identity"] = editor_identity


def _handle_brand_confirmation(client: ConsoleBackendClient, *, env_name: str, locale: str) -> None:
    pending = st.session_state.get("brand_pending_confirm")
    if pending and pending.get("environment") != env_name:
        st.session_state.pop("brand_pending_confirm", None)
        pending = None
    if not pending:
        return

    decision = render_confirmation_modal(
        title=translate("modal.confirm_title", locale=locale),
        message=(
            f"{translate('modal.confirm_env', locale=locale)}: {env_name} | "
            f"{translate('modal.confirm_action', locale=locale)}: {pending['label']} — "
            f"{translate('modal.confirm_warning', locale=locale)}"
        ),
        locale=locale,
        key_prefix="brand_confirm",
    )
    if decision == "confirm":
        st.session_state.pop("brand_pending_confirm", None)
        resp = client.request(
            pending["method"],
            pending["path"],
            params={"env": env_name},
            json_body=pending.get("payload"),
            form=pending.get("form"),
            files=pending.get("files"),
            target_env=env_name,
            idempotency_key=str(uuid.uuid4()),
        )
        if resp.status_code >= 400:
            st.session_state["brand_feedback"] = (
                "error",
                translate("branding.action_error", locale=locale, detail=_extract_error(resp)),
            )
        else:
            if pending.get("files"):
                saved = resp.json()["downstream_result"]
                st.session_state["brand_logo_url"] = saved["logo_url"]
                st.session_state["brand_uploaded_logo"] = saved["logo_url"]
                st.session_state["brand_logo_preview"] = pending["files"]["file"][1]
            st.session_state.pop("_brand_client_cache", None)
            st.session_state.pop(f"_ac_brand_cache_{env_name}", None)
            cid = resp.json().get("correlation_id", "")
            st.session_state["brand_feedback"] = (
                "success",
                translate("operations.dispatch_success", locale=locale, status="success", cid=cid),
            )
        st.rerun()
    elif decision == "cancel":
        st.session_state.pop("brand_pending_confirm", None)
        st.rerun()


def _render_brand_token_inputs(
    base_light: dict[str, str],
    base_dark: dict[str, str],
    *,
    locale: str,
) -> tuple[dict[str, str], dict[str, str]]:
    lc1, lc2, lc3 = st.columns(3)
    with lc1:
        light_paper = st.text_input(translate("branding.light_paper", locale=locale), value=base_light["paper"], key="brand_light_paper")
    with lc2:
        light_ink = st.text_input(translate("branding.light_ink", locale=locale), value=base_light["ink"], key="brand_light_ink")
    with lc3:
        light_accent = st.text_input(translate("branding.light_accent", locale=locale), value=base_light["accent"], key="brand_light_accent")

    dc1, dc2, dc3 = st.columns(3)
    with dc1:
        dark_paper = st.text_input(translate("branding.dark_paper", locale=locale), value=base_dark["paper"], key="brand_dark_paper")
    with dc2:
        dark_ink = st.text_input(translate("branding.dark_ink", locale=locale), value=base_dark["ink"], key="brand_dark_ink")
    with dc3:
        dark_accent = st.text_input(translate("branding.dark_accent", locale=locale), value=base_dark["accent"], key="brand_dark_accent")

    edited_light = {**base_light, "paper": light_paper.strip(), "ink": light_ink.strip(), "accent": light_accent.strip()}
    edited_dark = {**base_dark, "paper": dark_paper.strip(), "ink": dark_ink.strip(), "accent": dark_accent.strip()}
    with st.expander(translate("branding.additional_colors", locale=locale)):
        for column, mode, tokens in zip(st.columns(2), ("light", "dark"), (edited_light, edited_dark), strict=True):
            with column:
                st.caption(translate(f"app.theme_{mode}", locale=locale))
                for token in _ADDITIONAL_TOKENS:
                    tokens[token] = st.color_picker(
                        translate(f"branding.color_{token}", locale=locale),
                        value=tokens[token],
                        key=f"brand_{mode}_{token}",
                    )
    return edited_light, edited_dark


def _render_brand_logo_controls(
    *,
    env_name: str,
    logo_url: str,
    logo_alt_en: str,
    logo_alt_fr: str,
    locale: str,
) -> None:
    with st.expander(translate("branding.logo_upload_title", locale=locale)):
        uploaded = st.file_uploader(
            translate("branding.logo_file", locale=locale),
            type=["png", "jpeg", "jpg", "webp"],
            key="brand_logo_upload",
            max_upload_size=1,
        )
        if st.button(translate("branding.logo_upload", locale=locale), key="brand_upload_button", disabled=uploaded is None):
            if uploaded.size > MAX_LOGO_BYTES:
                st.error(translate("branding.logo_invalid", locale=locale))
            else:
                raw = uploaded.getvalue()
                try:
                    mime = validate_logo_bytes(raw, alt_en=logo_alt_en, alt_fr=logo_alt_fr)
                except ValueError:
                    st.error(translate("branding.logo_invalid", locale=locale))
                else:
                    st.session_state["brand_pending_confirm"] = {
                        "label": translate("branding.logo_upload", locale=locale),
                        "method": "POST",
                        "path": "/api/v1/console/brand/logo",
                        "form": {"alt_en": logo_alt_en, "alt_fr": logo_alt_fr},
                        "files": {"file": ("logo", raw, mime)},
                        "environment": env_name,
                    }
                    st.rerun()
        staged = st.session_state.get("brand_logo_preview")
        if staged and st.session_state.get("brand_uploaded_logo") == logo_url:
            st.image(staged, width=140, caption=translate("branding.logo_staged", locale=locale))


def _render_brand_actions_and_preview(
    client: ConsoleBackendClient,
    payload: dict[str, Any],
    *,
    env_name: str,
    locale: str,
) -> None:
    edited_light = payload["light_tokens"]
    edited_dark = payload["dark_tokens"]
    try:
        light_ratio = contrast_ratio(edited_light["ink"], edited_light["paper"])
        dark_ratio = contrast_ratio(edited_dark["ink"], edited_dark["paper"])
        all_passed, _checks = validate_palette_contrast(edited_light, edited_dark)
        _render_brand_samples(payload, locale=locale)
        st.caption(
            f"{translate('branding.wcag_status_label', locale=locale)}: "
            f"{translate('app.theme_light', locale=locale)} {light_ratio:.2f}:1 · "
            f"{translate('app.theme_dark', locale=locale)} {dark_ratio:.2f}:1"
        )
        if not all_passed:
            st.warning(translate("branding.preview_failed", locale=locale))
        else:
            st.success(translate("branding.preview_passed", locale=locale))
    except ValueError as exc:
        logger.warning("Invalid brand color value during contrast check (%s)", type(exc).__name__)
        st.error(translate("branding.preview_failed", locale=locale))

    b1, b2, b3 = st.columns(3)
    with b1:
        if st.button(translate("branding.preview_btn", locale=locale), key="brand_preview_btn"):
            resp = client.request(
                "POST",
                "/api/v1/console/brand/preview",
                params={"env": env_name},
                json_body=payload,
                target_env=env_name,
            )
            if resp.status_code >= 400:
                st.error(translate("branding.action_error", locale=locale, detail=_extract_error(resp)))
            else:
                res = resp.json().get("downstream_result") or {}
                if res.get("valid", True):
                    st.success(translate("branding.preview_passed", locale=locale))
                else:
                    st.warning(translate("branding.preview_failed", locale=locale))
    with b2:
        if st.button(translate("branding.publish_btn", locale=locale), key="brand_publish_btn", type="primary"):
            st.session_state["brand_pending_confirm"] = {
                "label": translate("branding.publish_btn", locale=locale),
                "method": "POST",
                "path": "/api/v1/console/brand/publish",
                "payload": payload,
                "environment": env_name,
            }
            st.rerun()
    with b3:
        if st.button(translate("branding.reset_btn", locale=locale), key="brand_reset_btn"):
            st.session_state["brand_pending_confirm"] = {
                "label": translate("branding.reset_btn", locale=locale),
                "method": "POST",
                "path": "/api/v1/console/brand/reset",
                "payload": None,
                "environment": env_name,
            }
            st.rerun()


def _render_brand_version_history(client: ConsoleBackendClient, *, env_name: str, locale: str) -> None:
    st.divider()
    st.header(translate("branding.versions_title", locale=locale), anchor=False)
    prof_resp = client.request("GET", "/api/v1/console/brand/profiles", params={"env": env_name})
    if prof_resp.status_code != 200:
        st.warning(_extract_error(prof_resp))
        return

    profiles = prof_resp.json()
    if not profiles:
        st.caption(translate("branding.no_versions", locale=locale))
        return

    for prof in profiles:
        ver = int(prof.get("version") or 1)
        vc1, vc2, vc3 = st.columns([3, 3, 2])
        vc1.markdown(
            f"**{translate('branding.version_label', locale=locale, version=ver)}** — "
            f"{prof.get('company_name', '')}"
        )
        vc2.caption(
            translate(
                "branding.published_by",
                locale=locale,
                actor=prof.get("published_by") or "system",
            )
        )
        with vc3:
            if st.button(translate("branding.restore_btn", locale=locale), key=f"brand_restore_{ver}"):
                st.session_state["brand_pending_confirm"] = {
                    "label": f"{translate('branding.restore_btn', locale=locale)} v{ver}",
                    "method": "POST",
                    "path": f"/api/v1/console/brand/restore/{ver}",
                    "payload": None,
                    "environment": env_name,
                }
                st.rerun()


def render_branding_panel(
    client: ConsoleBackendClient,
    *,
    env_name: str,
    active_brand: dict[str, Any],
    can_admin_brand: bool,
    primary_role: str,
    locale: str = "en",
) -> None:
    """Render Branding Studio with WCAG 2.1 AA contrast validation and version management."""
    st.caption(translate("branding.subtitle", locale=locale))

    feedback = st.session_state.pop("brand_feedback", None)
    if feedback:
        kind, msg = feedback
        if kind == "success":
            st.success(msg)
        elif kind == "warning":
            st.warning(msg)
        else:
            st.error(msg)

    if not can_admin_brand:
        st.info(
            translate(
                "branding.read_only_notice",
                locale=locale,
                role=translate(f"roles.{primary_role}", locale=locale),
            )
        )
        return

    _sync_brand_editor_state(env_name, active_brand)
    _handle_brand_confirmation(client, env_name=env_name, locale=locale)

    base_light = dict(active_brand.get("light_tokens") or DEFAULT_LIGHT_TOKENS)
    base_dark = dict(active_brand.get("dark_tokens") or DEFAULT_DARK_TOKENS)

    st.header(translate("branding.editor_title", locale=locale), anchor=False)
    company_name = st.text_input(
        translate("branding.company_name", locale=locale),
        value=str(active_brand.get("company_name") or DEFAULT_BRAND_PROFILE["company_name"]),
        key="brand_company_name",
    )
    c1, c2 = st.columns(2)
    with c1:
        logo_url = st.text_input(
            translate("branding.logo_url", locale=locale),
            value=str(active_brand.get("logo_url") or "/logo-mark.svg"),
            key="brand_logo_url",
        )
        logo_alt_en = st.text_input(
            translate("branding.logo_alt_en", locale=locale),
            value=str(active_brand.get("logo_alt_en") or "Company logo"),
            key="brand_logo_alt_en",
        )
    with c2:
        raw_theme_val = str(active_brand.get("default_theme_mode") or "light").strip().lower()
        theme_val = raw_theme_val if raw_theme_val in ("light", "dark") else "light"
        theme_idx = ["light", "dark"].index(theme_val)
        default_theme = st.selectbox(
            translate("branding.default_theme", locale=locale),
            options=["light", "dark"],
            index=theme_idx,
            key="brand_default_theme",
        )
        logo_alt_fr = st.text_input(
            translate("branding.logo_alt_fr", locale=locale),
            value=str(active_brand.get("logo_alt_fr") or "Logo de l'entreprise"),
            key="brand_logo_alt_fr",
        )

    edited_light, edited_dark = _render_brand_token_inputs(base_light, base_dark, locale=locale)
    _render_brand_logo_controls(
        env_name=env_name,
        logo_url=logo_url,
        logo_alt_en=logo_alt_en,
        logo_alt_fr=logo_alt_fr,
        locale=locale,
    )

    payload = {
        "company_name": company_name.strip() or "Data Platform",
        "logo_url": logo_url.strip() or "/logo-mark.svg",
        "logo_alt_en": logo_alt_en.strip() or "Company logo",
        "logo_alt_fr": logo_alt_fr.strip() or "Logo de l'entreprise",
        "default_theme_mode": default_theme,
        "light_tokens": edited_light,
        "dark_tokens": edited_dark,
    }
    _render_brand_actions_and_preview(client, payload, env_name=env_name, locale=locale)
    _render_brand_version_history(client, env_name=env_name, locale=locale)
