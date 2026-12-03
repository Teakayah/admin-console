"""Branding Studio panel: preview, WCAG contrast status, publish, restore, reset."""
from __future__ import annotations

import logging
import uuid
from html import escape
from typing import Any

import streamlit as st
from platform_ui.chrome import build_brand_logo_html, render_confirmation_modal
from platform_ui.tokens import contrast_ratio, validate_palette_contrast

from src.config import DEFAULT_BRAND_PROFILE, DEFAULT_DARK_TOKENS, DEFAULT_LIGHT_TOKENS
from src.ui.client import ConsoleBackendClient, translate

logger = logging.getLogger(__name__)


def _extract_error(resp) -> str:
    try:
        data = resp.json()
        return str(data.get("detail") or data)
    except Exception:
        return f"HTTP {resp.status_code}"


def _render_brand_samples(profile: dict[str, Any], *, locale: str) -> None:
    """Show validated light and dark color samples using the shared logo renderer."""
    logo = build_brand_logo_html(profile, locale=locale)
    name = escape(profile["company_name"])
    for column, mode in zip(st.columns(2), ("light", "dark"), strict=True):
        tokens = profile[f"{mode}_tokens"]
        label = escape(translate(f"app.theme_{mode}", locale=locale))
        column.html(
            f'<div class="admin-brand-sample" style="--sample-paper:{tokens["paper"]};'
            f'--sample-ink:{tokens["ink"]};--sample-accent:{tokens["accent"]};">'
            f'<p>{label}</p><div class="platform-brand">{logo}<strong>{name}</strong></div></div>'
        )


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

    pending = st.session_state.get("brand_pending_confirm")
    if pending:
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
                target_env=env_name,
                idempotency_key=str(uuid.uuid4()),
            )
            if resp.status_code >= 400:
                st.session_state["brand_feedback"] = (
                    "error",
                    translate("branding.action_error", locale=locale, detail=_extract_error(resp)),
                )
            else:
                st.session_state.pop("_brand_client_cache", None)
                cid = resp.json().get("correlation_id", "")
                st.session_state["brand_feedback"] = (
                    "success",
                    translate("operations.dispatch_success", locale=locale, status="success", cid=cid),
                )
            st.rerun()
        elif decision == "cancel":
            st.session_state.pop("brand_pending_confirm", None)
            st.rerun()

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
        default_theme = st.selectbox(
            translate("branding.default_theme", locale=locale),
            options=["system", "light", "dark"],
            index=["system", "light", "dark"].index(
                str(active_brand.get("default_theme_mode") or "system")
                if active_brand.get("default_theme_mode") in ("system", "light", "dark")
                else "system"
            ),
            key="brand_default_theme",
        )
        logo_alt_fr = st.text_input(
            translate("branding.logo_alt_fr", locale=locale),
            value=str(active_brand.get("logo_alt_fr") or "Logo de l'entreprise"),
            key="brand_logo_alt_fr",
        )

    lc1, lc2, lc3 = st.columns(3)
    with lc1:
        light_paper = st.text_input(
            translate("branding.light_paper", locale=locale),
            value=base_light["paper"],
            key="brand_light_paper",
        )
    with lc2:
        light_ink = st.text_input(
            translate("branding.light_ink", locale=locale),
            value=base_light["ink"],
            key="brand_light_ink",
        )
    with lc3:
        light_accent = st.text_input(
            translate("branding.light_accent", locale=locale),
            value=base_light["accent"],
            key="brand_light_accent",
        )

    dc1, dc2, dc3 = st.columns(3)
    with dc1:
        dark_paper = st.text_input(
            translate("branding.dark_paper", locale=locale),
            value=base_dark["paper"],
            key="brand_dark_paper",
        )
    with dc2:
        dark_ink = st.text_input(
            translate("branding.dark_ink", locale=locale),
            value=base_dark["ink"],
            key="brand_dark_ink",
        )
    with dc3:
        dark_accent = st.text_input(
            translate("branding.dark_accent", locale=locale),
            value=base_dark["accent"],
            key="brand_dark_accent",
        )

    edited_light = {**base_light, "paper": light_paper.strip(), "ink": light_ink.strip(), "accent": light_accent.strip()}
    edited_dark = {**base_dark, "paper": dark_paper.strip(), "ink": dark_ink.strip(), "accent": dark_accent.strip()}

    payload = {
        "company_name": company_name.strip() or "Data Platform",
        "logo_url": logo_url.strip() or "/logo-mark.svg",
        "logo_alt_en": logo_alt_en.strip() or "Company logo",
        "logo_alt_fr": logo_alt_fr.strip() or "Logo de l'entreprise",
        "default_theme_mode": default_theme,
        "light_tokens": edited_light,
        "dark_tokens": edited_dark,
    }

    # Validate color values before passing them into the preview's CSS.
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
            }
            st.rerun()
    with b3:
        if st.button(translate("branding.reset_btn", locale=locale), key="brand_reset_btn"):
            st.session_state["brand_pending_confirm"] = {
                "label": translate("branding.reset_btn", locale=locale),
                "method": "POST",
                "path": "/api/v1/console/brand/reset",
                "payload": None,
            }
            st.rerun()

    st.divider()
    st.header(translate("branding.versions_title", locale=locale), anchor=False)
    prof_resp = client.request("GET", "/api/v1/console/brand/profiles", params={"env": env_name})
    if prof_resp.status_code == 200:
        profiles = prof_resp.json()
        if not profiles:
            st.caption(translate("branding.no_versions", locale=locale))
        else:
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
                    if st.button(
                        translate("branding.restore_btn", locale=locale),
                        key=f"brand_restore_{ver}",
                    ):
                        st.session_state["brand_pending_confirm"] = {
                            "label": f"{translate('branding.restore_btn', locale=locale)} v{ver}",
                            "method": "POST",
                            "path": f"/api/v1/console/brand/restore/{ver}",
                            "payload": None,
                        }
                        st.rerun()
    else:
        st.warning(_extract_error(prof_resp))
