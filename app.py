"""Streamlit entrypoint for the Internal Admin Console built on ``platform-ui``."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import streamlit as st
from platform_ui.chrome import (
    render_footer,
    render_header,
    render_signin_hero,
    render_signin_view,
)
from platform_ui.components import render_section_header
from platform_ui.icons import FAVICON_PATH
from platform_ui.theme import DEFAULT_BRAND_PROFILE, get_theme_mode, inject_theme_css, normalize_brand_profile

from src.config import get_environment, get_redirect_uri, load_environments_registry
from src.ui.api_monitor import render_api_monitor, render_api_monitor_controls
from src.ui.audit import render_audit_panel
from src.ui.branding import render_branding_panel
from src.ui.client import (
    ConsoleBackendClient,
    build_brand_client,
    build_theme_preferences,
    translate,
)
from src.ui.governance import render_governance_panel
from src.ui.operations import render_operations_panel
from src.ui.overview import render_overview_panel

logger = logging.getLogger(__name__)


def _default_environment_name() -> str:
    """Resolve initial target environment from ``ENVIRONMENT`` or the configured registry."""
    current = get_environment()
    try:
        registry = load_environments_registry()
    except Exception:
        return current
    if current in registry:
        return current
    if registry:
        return next(iter(registry.keys()))
    return current


def _get_backend_client() -> ConsoleBackendClient:
    client = st.session_state.get("_ac_backend_client")
    if client is None:
        client = ConsoleBackendClient(browser_cookies=st.context.cookies)
        st.session_state["_ac_backend_client"] = client
    return client


def _resolve_brand_profile(client: ConsoleBackendClient, env_name: str) -> dict[str, Any]:
    api_brand = client.get_active_brand(env_name)
    if api_brand and "light_tokens" in api_brand:
        return normalize_brand_profile(api_brand)
    brand_client = st.session_state.get(f"_ac_brand_client_{env_name}")
    if brand_client is None:
        brand_client = build_brand_client(env_name)
        st.session_state[f"_ac_brand_client_{env_name}"] = brand_client
    return normalize_brand_profile(brand_client.get_active_profile() or DEFAULT_BRAND_PROFILE)


def main() -> None:
    icon_arg = str(FAVICON_PATH) if FAVICON_PATH.exists() else None
    st.set_page_config(
        page_title="Internal Admin Console",
        page_icon=icon_arg,
        layout="wide",
        initial_sidebar_state="collapsed",
    )

    if "ac_locale" not in st.session_state:
        st.session_state["ac_locale"] = "en"
    if "ac_tab" not in st.session_state:
        st.session_state["ac_tab"] = "overview"
    if "ac_env" not in st.session_state:
        st.session_state["ac_env"] = _default_environment_name()

    locale: str = st.session_state["ac_locale"]
    env_name: str = st.session_state["ac_env"]
    client = _get_backend_client()

    session_status = client.get_session_status()
    user: dict[str, Any] | None = session_status.get("user")
    theme_prefs = (
        build_theme_preferences(str(user["oid"]))
        if user and user.get("oid")
        else None
    )

    brand_profile = _resolve_brand_profile(client, env_name)
    theme_mode = get_theme_mode(brand_profile["default_theme_mode"], preferences=theme_prefs)
    inject_theme_css(
        brand_profile, theme_mode=theme_mode,
        app_stylesheet=Path(__file__).parent / "src" / "ui" / "editorial.css",
    )

    if not user:
        header_state = render_header(
            app_title=translate("app.title", locale=locale),
            brand_profile=brand_profile,
            brand_badge="OPS",
            locale=locale,
            theme_mode=theme_mode,
            theme_preferences=theme_prefs,
            page_title=translate("app.title", locale=locale),
            inject_observer=True,
        )
        if header_state["locale"] != locale or header_state["theme_mode"] != theme_mode:
            st.session_state["ac_locale"] = header_state["locale"]
            st.rerun()

        intro, action = st.columns([6, 4], gap="large")
        with intro:
            render_signin_hero(
                brand_profile,
                title=translate("app.title", locale=locale),
                eyebrow=translate("auth.eyebrow", locale=locale),
                headline=translate("auth.headline", locale=locale),
                subcopy=translate("auth.subcopy", locale=locale),
                badges=[
                    {"label": translate("app.eyebrow", locale=locale), "variant": "accent", "icon": "shield"}
                ],
                locale=locale,
            )

        redirect = urlsplit(get_redirect_uri())
        auth_url = f"{redirect.scheme}://{redirect.netloc}/api/v1/auth/login" if session_status.get("entra_configured") else None
        personas = client.list_mock_personas() if session_status.get("mock_auth_enabled") else []
        persona_items = [
            {
                "id": p["id"],
                "token": p["token"],
                "name": f"{p.get('label_fr' if locale == 'fr' else 'label_en', p['name'])} — {p['name']}",
            }
            for p in personas
        ]
        with action, st.container(key="platform_signin_panel"):
            if auth_url:
                st.subheader(translate("auth.sign_in_entra", locale=locale), anchor=False)
            elif not persona_items:
                st.info(translate("auth.entra_unconfigured", locale=locale))
            selected_auth = render_signin_view(
                locale=locale,
                auth_url=auth_url,
                dev_personas=persona_items,
                show_heading=False,
            )
        if selected_auth and selected_auth != "entra":
            try:
                client.mock_login(selected_auth)
                st.session_state["ac_tab"] = "overview"
                st.rerun()
            except Exception as exc:
                logger.warning("Mock sign-in failed (%s)", type(exc).__name__)
                st.error(translate("auth.sign_in_error", locale=locale))

        render_footer(locale=locale, extra_text=translate("app.title", locale=locale))
        return

    primary_role = str(user.get("primary_role") or "operations_viewer")
    role_label = translate(f"roles.{primary_role}", locale=locale)

    nav_tabs = [
        ("overview", translate("nav.overview", locale=locale)),
        ("api_monitor", translate("nav.api_monitor", locale=locale)),
        ("operations", translate("nav.operations", locale=locale)),
        ("branding", translate("nav.branding", locale=locale)),
        ("governance", translate("nav.governance", locale=locale)),
        ("audit", translate("nav.audit", locale=locale)),
    ]
    nav_icons = {
        "overview": "activity",
        "api_monitor": "barChart",
        "operations": "refresh",
        "branding": "tag",
        "governance": "shield",
        "audit": "book",
    }

    active_tab_id = st.session_state["ac_tab"]
    header_state = render_header(
        app_title=translate("app.title", locale=locale),
        brand_profile=brand_profile,
        brand_badge="OPS",
        nav_tabs=nav_tabs,
        nav_icons=nav_icons,
        show_nav_indices=True,
        active_tab=active_tab_id,
        locale=locale,
        theme_mode=theme_mode,
        theme_preferences=theme_prefs,
        user_email=str(user.get("email") or ""),
        user_role=role_label,
        page_title=f"{translate(f'{active_tab_id}.title', locale=locale)} — {translate('app.title', locale=locale)}",
        inject_observer=True,
    )

    if header_state["signed_out"]:
        client.logout()
        st.session_state.pop("ops_pending_confirm", None)
        st.session_state.pop("brand_pending_confirm", None)
        st.session_state.pop("gov_pending_confirm", None)
        st.session_state.pop("api_monitor_checks", None)
        st.session_state.pop("api_monitor_alert_filter", None)
        st.rerun()

    if header_state["locale"] != locale or header_state["theme_mode"] != theme_mode:
        st.session_state["ac_locale"] = header_state["locale"]
        st.rerun()

    if header_state["tab"] != st.session_state["ac_tab"]:
        st.session_state["ac_tab"] = header_state["tab"]
        st.rerun()

    environments = client.list_environments()
    env_by_name = {e["name"]: e for e in environments}
    if st.query_params.get("notification_view") == "api_monitor":
        target_env = st.query_params.get("env")
        if target_env in env_by_name and env_by_name[target_env]["can_view"]:
            st.session_state["ac_env"] = target_env
            st.session_state["ac_tab"] = "api_monitor"
        st.query_params.from_dict({
            key: st.query_params.get_all(key)
            for key in st.query_params if key not in {"notification_view", "env"}
        })
        st.rerun()
    env_names = list(env_by_name.keys()) or ["development"]
    if env_name not in env_by_name:
        env_name = env_names[0]
        st.session_state["ac_env"] = env_name

    active_tab = st.session_state["ac_tab"]
    active_env_meta = env_by_name.get(env_name, {})
    env_label = str(active_env_meta.get("label_fr" if locale == "fr" else "label_en", env_name))
    title = translate(f"{active_tab}.title", locale=locale)
    if active_tab == "api_monitor":
        render_section_header(title, level=1)
    else:
        st.title(title, anchor=False)

    auto_refresh = False
    with st.container(key="admin_context", horizontal=True, vertical_alignment="bottom"):
        chosen_env = st.selectbox(
            translate("app.environment_label", locale=locale),
            options=env_names,
            index=env_names.index(env_name),
            format_func=lambda n: str(
                env_by_name.get(n, {}).get("label_fr" if locale == "fr" else "label_en", n)
            ),
            key="ac_env_selector",
            width=310,
        )
        if chosen_env != env_name:
            st.session_state["ac_env"] = chosen_env
            st.rerun()
        if active_tab == "overview":
            st.button(translate("overview.refresh", locale=locale), key="overview_refresh_btn")
        elif active_tab == "api_monitor":
            auto_refresh = render_api_monitor_controls(
                locale=locale, docs_url=active_env_meta.get("diagnostics_links", {}).get("table_api_docs"),
            )

    if env_name == "production":
        st.warning(translate("app.production_warning", locale=locale))

    if active_tab == "overview":
        render_overview_panel(client, env_name=env_name, env_label=env_label, locale=locale)
    elif active_tab == "api_monitor":
        render_api_monitor(client, env_name=env_name, env_label=env_label, locale=locale, auto_refresh=auto_refresh)
    elif active_tab == "operations":
        render_operations_panel(
            client,
            env_name=env_name,
            can_operate=bool(active_env_meta.get("can_operate")),
            primary_role=primary_role,
            locale=locale,
        )
    elif active_tab == "branding":
        render_branding_panel(
            client,
            env_name=env_name,
            active_brand=brand_profile,
            can_admin_brand=bool(active_env_meta.get("can_admin_brand")),
            primary_role=primary_role,
            locale=locale,
        )
    elif active_tab == "governance":
        render_governance_panel(
            client,
            env_name=env_name,
            can_approve_access=bool(active_env_meta.get("can_approve_access")),
            primary_role=primary_role,
            locale=locale,
        )
    elif active_tab == "audit":
        render_audit_panel(client, env_name=env_name, locale=locale)

    render_footer(locale=locale, extra_text=f"{translate('app.title', locale=locale)} ({env_name})")


if __name__ == "__main__":
    main()
