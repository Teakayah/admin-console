"""Pluggable httpx AsyncClient factory backed by platform_core.http_client."""
from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from typing import AsyncIterator, Callable, Optional

import httpx
from platform_core.http_client import ServiceTransportPool, create_async_client

# Keep a slow service from exhausting the other panels' connection budgets.
_MONITORING_POOLS = {
    name: ServiceTransportPool(max_operations=4) for name in ("portal", "dictionary_api", "table_data_api")
}


@asynccontextmanager
async def monitoring_lifespan() -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        for pool in _MONITORING_POOLS.values():
            await stack.enter_async_context(pool.lifespan())
        yield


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


def get_service_transport(base_url: str) -> Optional[httpx.AsyncBaseTransport]:
    """Return a registered ASGI/mock transport for ``base_url`` if any."""
    return _service_transports.get(base_url.rstrip("/"))


def get_custom_client_factory() -> Optional[HttpClientFactory]:
    """Return the active custom ``httpx.AsyncClient`` factory if registered."""
    return _custom_factory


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
    monitoring: str | None = None,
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
    if transport is None and monitoring:
        async with _MONITORING_POOLS[monitoring].client(base_url=norm_url, timeout=timeout) as client:
            yield client
        return
    async with create_async_client(
        base_url=norm_url,
        timeout=timeout,
        transport=transport,
    ) as client:
        yield client
