"""X-Correlation-ID resolution and ASGI propagation via platform_core."""
from __future__ import annotations

import re
import uuid
from typing import Optional

from fastapi import Request
from platform_core.http_client import CORRELATION_HEADER, correlation_id_var
from platform_core.middleware import CorrelationIDMiddleware

_VALID_CORR_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

CorrelationIdMiddleware = CorrelationIDMiddleware


def resolve_correlation_id(candidate: Optional[str]) -> str:
    """Return ``candidate`` if safe and bounded, otherwise generate a UUID4 string."""
    val = (candidate or "").strip()
    if val and _VALID_CORR_RE.match(val):
        return val
    return str(uuid.uuid4())


def get_request_correlation_id(request: Request) -> str:
    """Return the request's resolved ``X-Correlation-ID``."""
    cid = getattr(request.state, "correlation_id", None) or correlation_id_var.get()
    if cid:
        return str(cid)
    cid = resolve_correlation_id(request.headers.get(CORRELATION_HEADER))
    request.state.correlation_id = cid
    return cid
