from unittest.mock import Mock

import pytest

from src import streamlit_app


def test_console_warms_assets_before_serving(monkeypatch):
    steps = []
    store = Mock()
    store.redis.ping.return_value = True
    store.db_manager.snapshot_path = "/snapshot"
    store.db_manager.query.side_effect = lambda _: steps.append("snapshot")
    monkeypatch.setattr(streamlit_app, "get_store", lambda: store)
    monkeypatch.setattr(streamlit_app, "load_environments_registry", lambda: steps.append("registry"))
    monkeypatch.setattr(streamlit_app, "import_module", lambda _: Mock(prepare_ui=lambda: steps.append("ui")))
    monkeypatch.setattr(streamlit_app, "streamlit_main", lambda *_a, **_kw: steps.append("server"))
    streamlit_app.main()
    assert steps == ["registry", "snapshot", "ui", "server"]


def test_console_does_not_serve_when_redis_is_unreachable(monkeypatch):
    store = Mock()
    store.redis.ping.return_value = False
    monkeypatch.setattr(streamlit_app, "get_store", lambda: store)
    monkeypatch.setattr(streamlit_app, "load_environments_registry", lambda: {})
    monkeypatch.setattr(streamlit_app, "streamlit_main", lambda *_a, **_kw: pytest.fail("Server started"))
    with pytest.raises(RuntimeError, match="Redis is unavailable"):
        streamlit_app.main()
