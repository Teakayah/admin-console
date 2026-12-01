"""Pluggable httpx AsyncClient factory for downstream calls and deterministic ASGI testing."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable, Optional

import httpx

HttpClientFactory = Callable[[float], httpx.AsyncClient]

_custom_factory: Optional[HttpClientFactory] = None
_service_transports: dict[str, httpx.AsyncBaseTransport] = {}


def set_http_client_factory(factory: Optional[HttpClientFactory]) -> None:
    """Register a custom ``httpx.AsyncClient`` factory (e.g. ``httpx.MockTransport`` in tests)."""
    global _custom_factory
    _custom_factory = factory


def register_service_transport(
    base_url: str, transport: httpx.AsyncBaseTransport
) -> None:
    """Bind an ``httpx.AsyncBaseTransport`` (such as ``httpx.ASGITransport``) to a base URL."""
    _service_transports[base_url.rstrip("/")] = transport


def clear_http_overrides() -> None:
    """Clear all registered custom client factories and per-URL ASGI transports."""
    global _custom_factory
    _custom_factory = None
    _service_transports.clear()


@asynccontextmanager
async def get_async_client(
    *,
    base_url: Optional[str] = None,
    timeout: float = 5.0,
) -> AsyncIterator[httpx.AsyncClient]:
    """Yield a configured ``httpx.AsyncClient`` honoring any registered test transport."""
    if _custom_factory is not None:
        client = _custom_factory(timeout)
        try:
            yield client
        finally:
            await client.aclose()
        return

    norm_url = (base_url or "").rstrip("/")
    transport = _service_transports.get(norm_url)
    async with httpx.AsyncClient(
        base_url=norm_url if norm_url else "",
        transport=transport,
        timeout=timeout,
    ) as client:
        yield client
