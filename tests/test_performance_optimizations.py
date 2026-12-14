"""Regression tests for Admin Console performance optimizations."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import httpx

from src.services import dispatcher


def test_fetch_active_brand_profile_caches_and_clears(monkeypatch):
    dispatcher.clear_brand_cache()
    now = [100.0]
    monkeypatch.setattr(dispatcher.time, "monotonic", lambda: now[0])
    calls = {"n": 0}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url, headers=None):
            calls["n"] += 1
            return httpx.Response(
                200,
                json={
                    "company_name": "Acme Org",
                    "light_tokens": dispatcher.DEFAULT_BRAND_PROFILE["light_tokens"],
                    "dark_tokens": dispatcher.DEFAULT_BRAND_PROFILE["dark_tokens"],
                },
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(dispatcher, "get_async_client", lambda **_kw: FakeClient())
    monkeypatch.setattr(
        dispatcher,
        "get_environment_config",
        lambda _env: type("Env", (), {"portal_url": "http://portal.local"})(),
    )

    p1 = asyncio.run(dispatcher.fetch_active_brand_profile(env_name="development", correlation_id="c1"))
    p2 = asyncio.run(dispatcher.fetch_active_brand_profile(env_name="development", correlation_id="c2"))
    assert p1["company_name"] == p2["company_name"] == "Acme Org"
    assert calls["n"] == 1

    dispatcher.clear_brand_cache("development")
    asyncio.run(dispatcher.fetch_active_brand_profile(env_name="development", correlation_id="c3"))
    assert calls["n"] == 2
    dispatcher.clear_brand_cache()


def test_data_apis_hub_skips_dataset_workload_calls_on_monitoring_and_gateway():
    from src.ui import data_apis

    requested_paths: list[str] = []
    client = MagicMock()
    client.request.side_effect = lambda method, path, **_kw: (
        requested_paths.append(path) or httpx.Response(200, json={})
    )

    with (
        patch.object(data_apis.st, "session_state", {"data_apis_subtab": "monitoring"}),
        patch.object(data_apis.st, "caption"),
        patch.object(data_apis.st, "columns", side_effect=lambda n: [MagicMock() for _ in range(n)]),
        patch.object(data_apis.st, "button", return_value=False),
        patch.object(data_apis, "_handle_confirmation"),
        patch.object(data_apis, "render_api_monitor"),
    ):
        data_apis.render_data_apis_hub(
            client,
            env_name="development",
            env_label="Development",
            can_approve_access=True,
            can_operate=True,
            primary_role="admin",
        )

    assert "/api/v1/console/table-api/datasets" not in requested_paths
    assert "/api/v1/console/table-api/workloads" not in requested_paths

    requested_paths.clear()
    with (
        patch.object(data_apis.st, "session_state", {"data_apis_subtab": "gateway"}),
        patch.object(data_apis.st, "caption"),
        patch.object(data_apis.st, "columns", side_effect=lambda n: [MagicMock() for _ in range(n)]),
        patch.object(data_apis.st, "button", return_value=False),
        patch.object(data_apis, "_handle_confirmation"),
        patch.object(data_apis, "_render_gateway_tab"),
    ):
        data_apis.render_data_apis_hub(
            client,
            env_name="development",
            env_label="Development",
            can_approve_access=True,
            can_operate=True,
            primary_role="admin",
        )

    assert "/api/v1/console/table-api/datasets" not in requested_paths
    assert "/api/v1/console/table-api/workloads" not in requested_paths
