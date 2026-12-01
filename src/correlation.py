"""X-Correlation-ID resolution and ASGI propagation middleware."""
from __future__ import annotations

import re
import uuid
from typing import Optional

from fastapi import Request

_VALID_CORR_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def resolve_correlation_id(candidate: Optional[str]) -> str:
    """Return ``candidate`` if safe and bounded, otherwise generate a UUID4 string."""
    val = (candidate or "").strip()
    if val and _VALID_CORR_RE.match(val):
        return val
    return str(uuid.uuid4())


def get_request_correlation_id(request: Request) -> str:
    """Return the request's resolved ``X-Correlation-ID``."""
    cid = getattr(request.state, "correlation_id", None)
    if cid:
        return str(cid)
    cid = resolve_correlation_id(request.headers.get("X-Correlation-ID"))
    request.state.correlation_id = cid
    return cid


class CorrelationIdMiddleware:
    """ASGI middleware extracting/generating ``X-Correlation-ID`` and echoing it on responses."""

    def __init__(self, app) -> None:
        self._app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        raw_headers = list(scope.get("headers", []))
        incoming = None
        for k, v in raw_headers:
            if k.lower() == b"x-correlation-id":
                incoming = v.decode("latin-1", errors="ignore")
                break
        cid = resolve_correlation_id(incoming)
        scope.setdefault("state", {})
        scope["state"]["correlation_id"] = cid

        async def _patched_send(message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"x-correlation-id"
                ]
                headers.append((b"x-correlation-id", cid.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        await self._app(scope, receive, _patched_send)
