"""Queue audit history from a quiesced legacy Admin Console SQLite backup."""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from platform_core.config import get_redis_url

from src.store import AUDIT_TABLE_NAME, StateStore, sanitize_details


def read_audit_backup(path: Path) -> list[dict]:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT event_id, correlation_id, service, environment, actor_email, actor_role, "
            "action, resource, outcome, created_at, details_json FROM console_audit_log"
        )
        audit = []
        for row in rows:
            item = dict(row)
            item["details_json"] = json.dumps(sanitize_details(json.loads(item["details_json"] or "{}")), sort_keys=True)
            audit.append(item)
        return audit


def import_audit(store: StateStore, rows: list[dict]) -> int:
    existing = {row["event_id"]: row for row in store._read_merged_audit_rows()}
    pending = []
    for row in rows:
        prior = existing.get(row["event_id"])
        if prior is None:
            pending.append(row)
        elif prior != row:
            raise ValueError("The destination has a conflicting audit event. Resolve it before importing.")
    for row in pending:
        store.outbox.write_upsert(AUDIT_TABLE_NAME, "event_id", row, correlation_id=row["correlation_id"])
    return len(pending)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--apply", action="store_true", help="Queue audit rows after checking the destination.")
    args = parser.parse_args()
    rows = read_audit_backup(args.backup)
    if not args.apply:
        print(f"{len(rows)} audit event(s) in backup")
        return
    if not get_redis_url():
        parser.error("REDIS_URL is required when applying a migration.")
    with closing(StateStore(allow_in_memory_fallback=False)) as store:
        print(f"{import_audit(store, rows)} audit event(s) queued")


if __name__ == "__main__":
    main()
