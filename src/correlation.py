"""X-Correlation-ID resolution and ASGI propagation via platform_core."""
from __future__ import annotations

from fastapi import Request
from platform_core.middleware import (
    CorrelationIDMiddleware,
    resolve_correlation_id,
    resolve_request_correlation_id,
)

__all__ = [
    "CorrelationIdMiddleware",
    "get_request_correlation_id",
    "resolve_correlation_id",
]

CorrelationIdMiddleware = CorrelationIDMiddleware


def get_request_correlation_id(request: Request) -> str:
    """Return the request's resolved ``X-Correlation-ID``."""
    return resolve_request_correlation_id(request)
