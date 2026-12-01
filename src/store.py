"""Thread-safe SQLite state store for sessions, health snapshots, idempotency, and audit logs."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.config import get_state_db_path

_SENSITIVE_DETAIL_KEYS = (
    "token",
    "secret",
    "password",
    "authorization",
    "cookie",
    "credential",
    "api_key",
    "client_secret",
    "rows",
    "row_values",
    "sample_rows",
    "raw_rows",
)


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp with ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sanitize_details(details: Any) -> dict[str, Any]:
    """Recursively strip/redact secret, token, credential, and table-row keys."""
    if not isinstance(details, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in details.items():
        lower_k = str(k).lower()
        if any(marker in lower_k for marker in _SENSITIVE_DETAIL_KEYS):
            clean[str(k)] = "[REDACTED]"
        elif isinstance(v, dict):
            clean[str(k)] = sanitize_details(v)
        elif isinstance(v, list):
            clean[str(k)] = [
                sanitize_details(item) if isinstance(item, dict) else item for item in v[:25]
            ]
        else:
            clean[str(k)] = v
    return clean


class StateStore:
    """Durable SQLite store for Admin Console state."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._db_path = db_path or get_state_db_path()
        self._lock = threading.RLock()
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    oid TEXT NOT NULL,
                    email TEXT NOT NULL,
                    name TEXT NOT NULL,
                    roles_json TEXT NOT NULL,
                    groups_json TEXT NOT NULL,
                    raw_token TEXT,
                    csrf_token TEXT NOT NULL,
                    auth_mode TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS service_health_snapshots (
                    env TEXT NOT NULL,
                    service TEXT NOT NULL,
                    status TEXT NOT NULL,
                    version TEXT NOT NULL,
                    git_sha TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    last_successful_at TEXT,
                    last_successful_sync_at TEXT,
                    last_failure TEXT,
                    metrics_json TEXT NOT NULL,
                    diagnostics_url TEXT,
                    PRIMARY KEY (env, service)
                );
                CREATE TABLE IF NOT EXISTS console_audit_log (
                    event_id TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    service TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    actor_email TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_corr ON console_audit_log (correlation_id);
                CREATE INDEX IF NOT EXISTS idx_audit_env_time ON console_audit_log (environment, created_at);
                CREATE TABLE IF NOT EXISTS idempotency_records (
                    idempotency_key TEXT NOT NULL,
                    actor_oid TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_env TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (idempotency_key, actor_oid, action, target_env)
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- Sessions ---------------------------------------------------------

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
    ) -> dict[str, Any]:
        now = time.time()
        expires_at = now + ttl_seconds
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO sessions (
                    session_id, oid, email, name, roles_json, groups_json,
                    raw_token, csrf_token, auth_mode, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    oid,
                    email,
                    name,
                    json.dumps(roles),
                    json.dumps(groups),
                    raw_token,
                    csrf_token,
                    auth_mode,
                    expires_at,
                    now,
                ),
            )
            self._conn.commit()
        return {
            "session_id": session_id,
            "oid": oid,
            "email": email,
            "name": name,
            "roles": roles,
            "groups": groups,
            "csrf_token": csrf_token,
            "auth_mode": auth_mode,
            "expires_at": expires_at,
        }

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        if not session_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if not row:
                return None
            if float(row["expires_at"]) <= time.time():
                self._conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
                self._conn.commit()
                return None
            return {
                "session_id": row["session_id"],
                "oid": row["oid"],
                "email": row["email"],
                "name": row["name"],
                "roles": json.loads(row["roles_json"]),
                "groups": json.loads(row["groups_json"]),
                "raw_token": row["raw_token"],
                "csrf_token": row["csrf_token"],
                "auth_mode": row["auth_mode"],
                "expires_at": row["expires_at"],
            }

    def delete_session(self, session_id: str) -> None:
        if not session_id:
            return
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            self._conn.commit()

    # ---- Health Snapshots -------------------------------------------------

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
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO service_health_snapshots (
                    env, service, status, version, git_sha, checked_at,
                    last_successful_at, last_successful_sync_at, last_failure,
                    metrics_json, diagnostics_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(env, service) DO UPDATE SET
                    status=excluded.status,
                    version=excluded.version,
                    git_sha=excluded.git_sha,
                    checked_at=excluded.checked_at,
                    last_successful_at=COALESCE(excluded.last_successful_at, service_health_snapshots.last_successful_at),
                    last_successful_sync_at=COALESCE(excluded.last_successful_sync_at, service_health_snapshots.last_successful_sync_at),
                    last_failure=excluded.last_failure,
                    metrics_json=excluded.metrics_json,
                    diagnostics_url=COALESCE(excluded.diagnostics_url, service_health_snapshots.diagnostics_url)
                """,
                (
                    env,
                    service,
                    status,
                    version,
                    git_sha,
                    checked_at,
                    last_successful_at,
                    last_successful_sync_at,
                    last_failure,
                    json.dumps(sanitize_details(metrics)),
                    diagnostics_url,
                ),
            )
            self._conn.commit()

    def get_health_snapshot(self, env: str, service: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM service_health_snapshots WHERE env = ? AND service = ?",
                (env, service),
            ).fetchone()
            if not row:
                return None
            return {
                "env": row["env"],
                "service": row["service"],
                "status": row["status"],
                "version": row["version"],
                "git_sha": row["git_sha"],
                "checked_at": row["checked_at"],
                "last_successful_at": row["last_successful_at"],
                "last_successful_sync_at": row["last_successful_sync_at"],
                "last_failure": row["last_failure"],
                "metrics": json.loads(row["metrics_json"]),
                "diagnostics_url": row["diagnostics_url"],
            }

    # ---- Console Dispatch Audit Log --------------------------------------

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
        event_id = f"ac-{uuid.uuid4()}"
        created_at = utc_now_iso()
        clean_details = sanitize_details(details or {})
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO console_audit_log (
                    event_id, correlation_id, service, environment, actor_email,
                    actor_role, action, resource, outcome, created_at, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    correlation_id,
                    service,
                    environment,
                    actor_email,
                    actor_role,
                    action,
                    resource,
                    outcome,
                    created_at,
                    json.dumps(clean_details),
                ),
            )
            self._conn.commit()
        return {
            "event_id": event_id,
            "correlation_id": correlation_id,
            "service": service,
            "environment": environment,
            "actor_email": actor_email,
            "actor_role": actor_role,
            "action": action,
            "resource": resource,
            "outcome": outcome,
            "created_at": created_at,
            "details": clean_details,
        }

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
        clauses: list[str] = []
        params: list[Any] = []
        if environment:
            clauses.append("environment = ?")
            params.append(environment)
        if correlation_id:
            clauses.append("correlation_id = ?")
            params.append(correlation_id)
        if actor:
            clauses.append("LOWER(actor_email) LIKE ?")
            params.append(f"%{actor.lower()}%")
        if action:
            clauses.append("LOWER(action) LIKE ?")
            params.append(f"%{action.lower()}%")
        if outcome:
            clauses.append("LOWER(outcome) = ?")
            params.append(outcome.lower())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM console_audit_log {where_sql} "
            "ORDER BY created_at DESC LIMIT ?"
        )
        params.append(max(1, min(limit, 500)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [
                {
                    "event_id": r["event_id"],
                    "correlation_id": r["correlation_id"],
                    "service": r["service"],
                    "environment": r["environment"],
                    "actor_email": r["actor_email"],
                    "actor_role": r["actor_role"],
                    "action": r["action"],
                    "resource": r["resource"],
                    "outcome": r["outcome"],
                    "created_at": r["created_at"],
                    "details": json.loads(r["details_json"]),
                }
                for r in rows
            ]

    # ---- Idempotency Store -----------------------------------------------

    def get_idempotency_record(
        self,
        *,
        idempotency_key: str,
        actor_oid: str,
        action: str,
        target_env: str,
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM idempotency_records
                WHERE idempotency_key = ? AND actor_oid = ? AND action = ? AND target_env = ?
                """,
                (idempotency_key, actor_oid, action, target_env),
            ).fetchone()
            if not row:
                return None
            return {
                "request_hash": row["request_hash"],
                "status_code": int(row["status_code"]),
                "response": json.loads(row["response_json"]),
            }

    def save_idempotency_record(
        self,
        *,
        idempotency_key: str,
        actor_oid: str,
        action: str,
        target_env: str,
        request_hash: str,
        status_code: int,
        response: Any,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO idempotency_records (
                    idempotency_key, actor_oid, action, target_env,
                    request_hash, status_code, response_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    actor_oid,
                    action,
                    target_env,
                    request_hash,
                    int(status_code),
                    json.dumps(response),
                    time.time(),
                ),
            )
            self._conn.commit()


_store_lock = threading.Lock()
_store_instance: Optional[StateStore] = None
_store_path: Optional[str] = None


def get_store() -> StateStore:
    """Return the singleton :class:`StateStore` (reopening if ``STATE_DB_PATH`` changed)."""
    global _store_instance, _store_path
    desired_path = get_state_db_path()
    with _store_lock:
        if _store_instance is None or _store_path != desired_path:
            if _store_instance is not None:
                _store_instance.close()
            _store_instance = StateStore(desired_path)
            _store_path = desired_path
        return _store_instance


def reset_store() -> None:
    """Close and clear the cached store instance (primarily for tests)."""
    global _store_instance, _store_path
    with _store_lock:
        if _store_instance is not None:
            _store_instance.close()
        _store_instance = None
        _store_path = None
