"""Redis + Write-Behind Outbox + Read-Only DuckDB snapshot state store (zero SQLite)."""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from platform_core.admin import (
    AdminAuditStore,
    AuditEvent as PlatformAuditEvent,
    IdempotencyGuard,
    sanitize_audit_details,
)
from platform_core.db import ReadOnlyDuckDBManager
from platform_core.outbox import WriteBehindStore, run_with_snapshot_reload, utc_now_iso
from platform_core.preferences import THEME_PREFERENCES_TABLE
from platform_core.redis_client import (
    InMemoryRedisClient,
    RedisClient,
    get_redis_client,
)
from platform_core.sync_worker import (
    DatabricksSQLWarehouseSink,
    InMemoryWarehouseSink,
    PlatformSyncWorker,
    RedisDemoWarehouseSink,
    WarehouseSink,
)

from src.config import (
    get_environment,
    ConfigError,
    get_redis_password,
    get_redis_ssl_ca_certs,
    get_redis_url,
    get_snapshot_db_path,
)

AUDIT_TABLE_NAME = "console_audit_log"
CLIENT_ONBOARDING_TABLE = "console_client_onboarding"
DURABLE_TABLES = (AUDIT_TABLE_NAME, THEME_PREFERENCES_TABLE, CLIENT_ONBOARDING_TABLE)


def sanitize_details(details: Any) -> dict[str, Any]:
    """Recursively strip/redact secret, token, credential, and table-row keys."""
    if not isinstance(details, dict):
        return {}
    return sanitize_audit_details(details)


class StateStore:
    """Platform-standardized store backed by Redis + WriteBehindStore + RO DuckDB snapshots."""

    def __init__(
        self,
        *,
        redis_client: Optional[RedisClient] = None,
        snapshot_path: Optional[str | Path] = None,
        key_prefix: str = "ac",
        allow_in_memory_fallback: Optional[bool] = None,
    ) -> None:
        if redis_client is not None:
            self.redis: RedisClient = redis_client
        else:
            fallback = (
                allow_in_memory_fallback
                if allow_in_memory_fallback is not None
                else get_environment() == "development"
            )
            self.redis = get_redis_client(
                get_redis_url(),
                allow_in_memory_fallback=fallback,
                password=get_redis_password(),
                ssl_ca_certs=get_redis_ssl_ca_certs(),
            )

        self.key_prefix = key_prefix
        resolved_snap = str(snapshot_path) if snapshot_path is not None else get_snapshot_db_path()
        self.snapshot_path: Optional[Path] = Path(resolved_snap) if resolved_snap else None
        initial_snap = (
            self.snapshot_path
            if self.snapshot_path is not None and self.snapshot_path.is_file()
            else None
        )
        self.db_manager = ReadOnlyDuckDBManager(initial_snap)
        self.outbox = WriteBehindStore(
            self.redis, stream_name=f"{key_prefix}:stream:pending_sync",
            overlay_prefix=f"{key_prefix}:overlay", epoch_key=f"{key_prefix}:cache_epoch",
        )
        self.dlq_stream = f"{self.outbox.stream_name}:dlq"
        self.audit_store = AdminAuditStore(
            self.outbox,
            db_manager=self.db_manager,
            table_name=AUDIT_TABLE_NAME,
        )
        self.idempotency = IdempotencyGuard(
            self.redis,
            ttl_seconds=86400,
            key_prefix=f"{self.key_prefix}:idemp",
        )
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self.db_manager.close()

    def reload_snapshot(self, path: Optional[str | Path] = None) -> bool:
        """Reload the read-only DuckDB snapshot if present on disk."""
        target = Path(path) if path is not None else self.snapshot_path
        if target is None or not target.is_file():
            return False
        self.snapshot_path = target
        self.db_manager.swap_snapshot(target)
        return True

    def create_sync_worker(
        self,
        *,
        sink: Optional[WarehouseSink] = None,
        consumer_name: str = "admin-console-worker-1",
    ) -> PlatformSyncWorker:
        """Construct a worker for this Console instance's outbox."""
        if sink is None:
            if get_environment() != "development":
                raise ConfigError("A durable warehouse sink is required for admin-console sync.")
            sink = RedisDemoWarehouseSink(
                self.redis, key_prefix=f"{self.key_prefix}:demo-warehouse", tables=DURABLE_TABLES,
            )
        return PlatformSyncWorker(
            redis_client=self.redis,
            sink=sink,
            outbox=self.outbox,
            stream_name=self.outbox.stream_name,
            dlq_stream=self.dlq_stream,
            group_name="admin-console-sync-workers",
            consumer_name=consumer_name,
        )

    # ---- Ephemeral Sessions (Redis TTL) -----------------------------------

    def _session_key(self, session_id: str) -> str:
        return f"{self.key_prefix}:session:{session_id}"

    def create_session(
        self,
        *,
        session_id: str,
        oid: str,
        email: str,
        name: str,
        roles: list[str],
        groups: list[str],
        raw_token: Optional[str],
        csrf_token: str,
        auth_mode: str,
        ttl_seconds: int,
        home_account_id: str = "",
        msal_cache: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        expires_at = now + ttl_seconds
        record = {
            "session_id": session_id,
            "oid": oid,
            "home_account_id": home_account_id,
            "email": email,
            "name": name,
            "roles": list(roles),
            "groups": list(groups),
            "raw_token": raw_token,
            "csrf_token": csrf_token,
            "auth_mode": auth_mode,
            "msal_cache": msal_cache,
            "expires_at": expires_at,
            "created_at": now,
        }
        self.redis.set(
            self._session_key(session_id),
            json.dumps(record),
            ex=max(1, int(ttl_seconds)),
        )
        return {
            "session_id": session_id,
            "oid": oid,
            "email": email,
            "name": name,
            "roles": list(roles),
            "groups": list(groups),
            "csrf_token": csrf_token,
            "auth_mode": auth_mode,
            "expires_at": expires_at,
        }

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        if not session_id:
            return None
        raw = self.redis.get(self._session_key(session_id))
        if not raw:
            return None
        record = json.loads(raw)
        if float(record.get("expires_at", 0)) <= time.time():
            self.redis.delete(self._session_key(session_id))
            return None
        return record

    def delete_session(self, session_id: str) -> None:
        if not session_id:
            return
        self.redis.delete(self._session_key(session_id))

    # ---- Ephemeral Health Snapshots (Redis) -------------------------------

    def _health_key(self, env: str) -> str:
        return f"{self.key_prefix}:health:{env.strip().lower()}"

    def upsert_health_snapshot(
        self,
        *,
        env: str,
        service: str,
        status: str,
        version: str,
        git_sha: str,
        checked_at: str,
        last_successful_at: Optional[str],
        last_successful_sync_at: Optional[str],
        last_failure: Optional[str],
        metrics: dict[str, Any],
        diagnostics_url: Optional[str],
    ) -> None:
        key = self._health_key(env)
        prior = self.get_health_snapshot(env, service) or {}
        record = {
            "env": env,
            "service": service,
            "status": status,
            "version": version,
            "git_sha": git_sha,
            "checked_at": checked_at,
            "last_successful_at": last_successful_at
            if last_successful_at is not None
            else prior.get("last_successful_at"),
            "last_successful_sync_at": last_successful_sync_at
            if last_successful_sync_at is not None
            else prior.get("last_successful_sync_at"),
            "last_failure": last_failure,
            "metrics": sanitize_details(metrics),
            "diagnostics_url": diagnostics_url
            if diagnostics_url is not None
            else prior.get("diagnostics_url"),
        }
        self.redis.hset(key, service, json.dumps(record))

    def get_health_snapshot(self, env: str, service: str) -> Optional[dict[str, Any]]:
        raw = self.redis.hget(self._health_key(env), service)
        if not raw:
            return None
        return json.loads(raw)

    # ---- Durable Console Audit Log (Redis Overlay + Outbox + RO DuckDB) ---

    def record_audit_event(
        self,
        *,
        correlation_id: str,
        environment: str,
        actor_email: str,
        actor_role: str,
        action: str,
        resource: str,
        outcome: str,
        details: Optional[dict[str, Any]] = None,
        service: str = "admin-console",
    ) -> dict[str, Any]:
        event = PlatformAuditEvent(
            event_id=f"ac-{uuid.uuid4()}",
            correlation_id=correlation_id,
            service=service,
            environment=environment,
            actor_email=actor_email,
            actor_role=actor_role,
            action=action,
            resource=resource,
            outcome=outcome,
            created_at=utc_now_iso(),
            details=sanitize_details(details or {}),
        )
        stored = self.audit_store.record_event(event)
        return stored.model_dump()

    def _read_merged_audit_rows(self) -> list[dict[str, Any]]:
        def _read() -> list[dict[str, Any]]:
            base_rows, generation = self.db_manager.read_table_with_generation(AUDIT_TABLE_NAME)
            return self.outbox.read_merged(
                AUDIT_TABLE_NAME,
                base_rows,
                "event_id",
                snapshot_generation=generation,
            )

        return run_with_snapshot_reload(_read, self.reload_snapshot)

    def read_client_onboarding(self, environment: str, onboarding_id: str | None = None) -> list[dict[str, Any]]:
        def _read():
            if onboarding_id is None:
                rows, generation = self.db_manager.read_table_with_generation(CLIENT_ONBOARDING_TABLE)
            else:
                rows, generation = self.db_manager.read_row_with_generation(CLIENT_ONBOARDING_TABLE, "id", onboarding_id)
            return self.outbox.read_merged(
                CLIENT_ONBOARDING_TABLE, rows, "id", snapshot_generation=generation, pk_value=onboarding_id,
            )

        return [
            {**json.loads(row["payload_json"]), "id": row["id"], "created_at": row["created_at"]}
            for row in run_with_snapshot_reload(_read, self.reload_snapshot) if row["environment"] == environment
        ]

    def save_client_onboarding(self, environment: str, record: dict[str, Any], *, actor: str) -> None:
        payload = {key: value for key, value in record.items() if key not in {"id", "created_at"}}
        self.outbox.write_upsert(
            CLIENT_ONBOARDING_TABLE, "id",
            {"id": record["id"], "environment": environment, "created_at": record["created_at"],
             "payload_json": json.dumps(payload)},
            actor=actor,
        )

    def list_audit_events(
        self,
        *,
        environment: Optional[str] = None,
        correlation_id: Optional[str] = None,
        actor: Optional[str] = None,
        action: Optional[str] = None,
        outcome: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        merged = self._read_merged_audit_rows()
        results: list[dict[str, Any]] = []
        for row in merged:
            row_env = str(row.get("environment") or "")
            row_cid = str(row.get("correlation_id") or "")
            row_actor = str(row.get("actor_email") or "")
            row_action = str(row.get("action") or "")
            row_outcome = str(row.get("outcome") or "")

            if environment and row_env != environment:
                continue
            if correlation_id and row_cid != correlation_id:
                continue
            if actor and actor.lower() not in row_actor.lower():
                continue
            if action and action.lower() not in row_action.lower():
                continue
            if outcome and row_outcome.lower() != outcome.lower():
                continue

            raw_details = row.get("details_json")
            if isinstance(raw_details, str):
                parsed_details = json.loads(raw_details) if raw_details else {}
            elif isinstance(row.get("details"), dict):
                parsed_details = row["details"]
            else:
                parsed_details = {}

            results.append(
                {
                    "event_id": str(row.get("event_id") or ""),
                    "correlation_id": row_cid,
                    "service": str(row.get("service") or "admin-console"),
                    "environment": row_env,
                    "actor_email": row_actor,
                    "actor_role": str(row.get("actor_role") or ""),
                    "action": row_action,
                    "resource": str(row.get("resource") or ""),
                    "outcome": row_outcome,
                    "created_at": str(row.get("created_at") or ""),
                    "details": sanitize_details(parsed_details),
                }
            )

        results.sort(key=lambda r: r["created_at"], reverse=True)
        capped = max(1, min(int(limit), 500))
        return results[:capped]

    # ---- DLQ Inspection & Safe Retry --------------------------------------

    @staticmethod
    def _dlq_environment(fields: dict[str, str]) -> str | None:
        table = fields.get("table")
        if table == THEME_PREFERENCES_TABLE:
            return get_environment()
        if table in {AUDIT_TABLE_NAME, CLIENT_ONBOARDING_TABLE}:
            try:
                return json.loads(fields.get("payload_json", "{}")).get("environment")
            except (ValueError, AttributeError):
                return None
        return None

    def inspect_dlq(self, *, environment: str, count: int = 100) -> list[dict[str, Any]]:
        """Inspect dead letters for one authorized environment."""
        entries = self.redis.xrange(self.dlq_stream)
        return [{"dlq_id": sid, **fields} for sid, fields in entries if self._dlq_environment(fields) == environment][:count]

    def retry_dlq_entry(self, dlq_id: str, *, environment: str) -> Optional[dict[str, Any]]:
        """Move a dead letter back to the outbox while its overlay revision is current."""
        matches = self.redis.xrange(self.dlq_stream, min=dlq_id, max=dlq_id, count=1)
        if not matches:
            return None
        entry_id, fields = matches[0]
        if self._dlq_environment(fields) != environment or not fields.get("revision"):
            return None
        overlay = self.outbox.overlay_key(fields["table"])
        current = self.redis.hget(overlay, fields["pk_value"])
        if not current or json.loads(current).get("_revision") != fields["revision"]:
            return None
        requeue_fields = {
            "op": str(fields.get("op") or "upsert"),
            "table": str(fields.get("table") or ""),
            "pk_field": str(fields.get("pk_field") or ""),
            "pk_value": str(fields.get("pk_value") or ""),
            "payload_json": str(fields.get("payload_json") or "{}"),
            "updated_at": str(fields.get("updated_at") or utc_now_iso()),
            "actor": str(fields.get("actor") or ""),
            "correlation_id": str(fields.get("correlation_id") or ""),
            "attempts": "0",
        }
        requeue_fields["revision"] = fields["revision"]
        stream_id = self.redis.requeue_if_current(
            self.dlq_stream, self.outbox.stream_name, entry_id, overlay, fields["pk_value"], current, requeue_fields,
        )
        if stream_id is None:
            return None
        return {
            "dlq_id": entry_id,
            "requeued_stream_id": stream_id,
            "table": requeue_fields["table"],
            "pk_value": requeue_fields["pk_value"],
        }


_store_lock = threading.Lock()
_store_instance: Optional[StateStore] = None


def get_store() -> StateStore:
    """Return the singleton :class:`StateStore` backed by Redis and RO DuckDB."""
    global _store_instance
    with _store_lock:
        if _store_instance is None:
            _store_instance = StateStore()
        return _store_instance


def reset_store(
    *,
    redis_client: Optional[RedisClient] = None,
    snapshot_path: Optional[str | Path] = None,
    use_in_memory_redis: Optional[bool] = None,
) -> Optional[StateStore]:
    """Close and clear (or re-seed for tests) the cached :class:`StateStore`."""
    global _store_instance
    with _store_lock:
        if _store_instance is not None:
            _store_instance.close()
            _store_instance = None
        if redis_client is not None or use_in_memory_redis:
            client = redis_client or InMemoryRedisClient()
            _store_instance = StateStore(
                redis_client=client,
                snapshot_path=snapshot_path,
            )
            return _store_instance
        return None


__all__ = [
    "AUDIT_TABLE_NAME",
    "DatabricksSQLWarehouseSink",
    "InMemoryRedisClient",
    "InMemoryWarehouseSink",
    "PlatformSyncWorker",
    "StateStore",
    "get_store",
    "reset_store",
    "sanitize_details",
    "utc_now_iso",
]
