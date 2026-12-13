"""Shared path-segment validation helpers for Admin Console action routers."""
from __future__ import annotations

import re

from fastapi import HTTPException, status

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _validate_segment(value: str, label: str) -> str:
    if not _SAFE_SEGMENT_RE.match(value) or ".." in value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} identifier.",
        )
    return value
