"""Streamlit UI modules for the Internal Admin Console built on ``platform-ui``."""
from __future__ import annotations

from src.ui.client import ConsoleBackendClient, get_locale_catalog, translate

__all__ = [
    "ConsoleBackendClient",
    "get_locale_catalog",
    "translate",
]
