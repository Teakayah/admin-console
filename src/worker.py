"""Run the singleton audit and theme snapshot worker."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time

from platform_core.config import ConfigError, get_environment
from platform_core.redis_client import RedisError
from platform_core.sync_worker import DatabricksSQLWarehouseSink, WarehouseUnavailable

from src.store import DURABLE_TABLES, get_store

logger = logging.getLogger(__name__)


def build_worker(store):
    names = {
        "catalog": "WAREHOUSE_SYNC_CATALOG", "schema": "WAREHOUSE_SYNC_SCHEMA",
        "host": "DATABRICKS_HOST", "warehouse_id": "DATABRICKS_WAREHOUSE_ID",
        "client_id": "WAREHOUSE_SYNC_CLIENT_ID", "client_secret": "WAREHOUSE_SYNC_CLIENT_SECRET",
    }
    config = {key: os.environ.get(name, "").strip() for key, name in names.items()}
    if get_environment() == "development" and not any(config.values()):
        return store.create_sync_worker()
    if not all(config.values()):
        raise ConfigError("The audit sync worker requires a workspace, SQL warehouse, target schema, and OAuth service principal.")
    return store.create_sync_worker(sink=DatabricksSQLWarehouseSink.from_service_principal(**config))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Drain the current outbox and publish a snapshot.")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    args = parser.parse_args()
    if args.poll_interval <= 0:
        parser.error("--poll-interval must be positive.")

    logging.basicConfig(level=logging.INFO)
    store = get_store()
    if store.snapshot_path is None:
        raise ConfigError("SNAPSHOT_DB_PATH is required for the audit sync worker.")
    worker = build_worker(store)
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())

    next_refresh = 0.0
    try:
        while not stop.is_set():
            try:
                acked = 0
                while not stop.is_set():
                    drained = worker.drain_once()
                    acked += drained.acked
                    if drained.dlq:
                        logger.error("Audit sync moved %d write(s) to the dead-letter queue", drained.dlq)
                    if not drained.acked and not drained.dlq:
                        break
                if acked or time.monotonic() >= next_refresh:
                    worker.rebuild_ro_snapshot(store.snapshot_path, DURABLE_TABLES)
                    next_refresh = time.monotonic() + 300
            except (WarehouseUnavailable, RedisError, OSError) as exc:
                if args.once:
                    raise
                next_refresh = 0.0
                logger.warning("Audit sync deferred (%s)", type(exc).__name__)
            if args.once:
                return
            stop.wait(args.poll_interval)
    finally:
        store.close()


if __name__ == "__main__":
    main()
