from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from src.ui import monitoring


@pytest.mark.parametrize("change", ["logout", "role", "environment", "unavailable", "page"])
def test_live_panel_rechecks_access_before_refresh(monkeypatch, change):
    session = {"ac_env": "dev", "ac_tab": "overview", "ac_locale": "en"}
    fake = SimpleNamespace(
        session_state=session, fragment=Mock(return_value=lambda f: f), rerun=Mock(),
    )
    monkeypatch.setattr(monitoring, "st", fake)
    user = {"oid": "one", "roles": ["operator"], "allowed_environments": ["dev"]}
    monitoring.bind_monitor_session(user)
    client = Mock()
    client.get_session_status.return_value = {"user": user}
    render = Mock()
    live = monitoring.monitor_fragment(
        client, env_name="dev", locale="en", tab="overview", refresh=True,
    )(render)
    fake.fragment.assert_called_once_with(run_every=30)
    live()
    client.get_session_status.assert_not_called()
    live()
    assert render.call_count == 2

    if change == "logout":
        client.get_session_status.return_value = {"user": None}
    elif change == "role":
        user["roles"] = ["viewer"]
    elif change == "environment":
        user["allowed_environments"] = []
    elif change == "page":
        session["ac_tab"] = "branding"
    else:
        client.get_session_status.side_effect = httpx.ConnectError("unavailable")

    live()
    fake.rerun.assert_called_once()
    assert render.call_count == 2


def test_operator_change_clears_history_and_pending_actions(monkeypatch):
    state = {}
    monkeypatch.setattr(monitoring, "st", SimpleNamespace(session_state=state))
    monitoring.bind_monitor_session({"oid": "alice"})
    state.update(api_monitor_checks={"dev": []}, data_apis_pending_confirm={"label": "pending"})
    monitoring.bind_monitor_session({"oid": "bob"})
    assert "api_monitor_checks" not in state
    assert "data_apis_pending_confirm" not in state
