"""Prepare Admin Console UI dependencies before opening the Streamlit port."""

from __future__ import annotations

import sys
from importlib import import_module

from streamlit.web.cli import main as streamlit_main

from src.config import get_environment, load_environments_registry
from src.store import get_store


def main() -> None:
    load_environments_registry()
    store = get_store()
    if not store.redis.ping():
        raise RuntimeError("Admin Console Redis is unavailable.")
    if store.db_manager.snapshot_path is None and get_environment() != "development":
        if not store.reload_snapshot():
            raise RuntimeError("Admin Console snapshot is unavailable.")
    if store.db_manager.snapshot_path is not None:
        store.db_manager.query("SELECT 1")

    # Importing the entrypoint initializes its page definitions, not a session.
    import_module("app").prepare_ui()
    streamlit_main(["run", "app.py", *sys.argv[1:]], prog_name="streamlit")


if __name__ == "__main__":
    main()
