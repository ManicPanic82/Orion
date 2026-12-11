"""SQLite-backed persistence for permission state.

Grants, approval decisions and the audit trail are authoritative state: they
must survive a Core restart (ARCHITECTURE section 8). They are stored as
validated JSON payloads in SQLite alongside the other Orion stores. Only
hashes and already-redacted fields are persisted — never raw request arguments.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orion.permissions.models import ApprovalRequest, AuditRecord, PermissionGrant

SCHEMA_VERSION = 1

_CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS permission_grants (
    grant_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS permission_approvals (
    approval_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS permission_audit (
    audit_id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_permission_audit_timestamp
    ON permission_audit(timestamp);
CREATE TABLE IF NOT EXISTS permission_policy (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    payload TEXT NOT NULL
);
"""


@dataclass(slots=True)
class PermissionState:
    """A consistent snapshot of the persisted permission state."""

    grants: dict[str, PermissionGrant]
    approvals: dict[str, ApprovalRequest]
    audit: list[AuditRecord]
    policy: dict[str, Any] | None = None


class PermissionStore:
    """Durable storage for grants, approvals and audit records."""

    def __init__(self, db_path: Any) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._migrate()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _migrate(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.cursor()
                cur.executescript(_CREATE_TABLES)
                cur.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)",
                    (SCHEMA_VERSION,),
                )
                conn.commit()
            finally:
                conn.close()

    def load(self) -> PermissionState:
        """Load all persisted state; a malformed row fails the whole load."""
        with self._lock:
            conn = self._connect()
            try:
                grants = {
                    row["grant_id"]: PermissionGrant.from_dict(json.loads(row["payload"]))
                    for row in conn.execute("SELECT grant_id, payload FROM permission_grants")
                }
                approvals = {
                    row["approval_id"]: ApprovalRequest.from_dict(json.loads(row["payload"]))
                    for row in conn.execute("SELECT approval_id, payload FROM permission_approvals")
                }
                audit = [
                    AuditRecord.from_dict(json.loads(row["payload"]))
                    for row in conn.execute(
                        "SELECT payload FROM permission_audit ORDER BY timestamp, audit_id"
                    )
                ]
                policy_row = conn.execute(
                    "SELECT payload FROM permission_policy WHERE id = 1"
                ).fetchone()
                policy = json.loads(policy_row["payload"]) if policy_row is not None else None
                return PermissionState(
                    grants=grants, approvals=approvals, audit=audit, policy=policy
                )
            finally:
                conn.close()

    def save_policy(self, policy: dict[str, Any]) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO permission_policy (id, payload) VALUES (1, ?)",
                    (json.dumps(policy),),
                )
                conn.commit()
            finally:
                conn.close()

    def clear_policy(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM permission_policy WHERE id = 1")
                conn.commit()
            finally:
                conn.close()

    def save_grant(self, grant: PermissionGrant) -> None:
        self._upsert("permission_grants", "grant_id", grant.grant_id, grant.as_dict())

    def save_approval(self, approval: ApprovalRequest) -> None:
        self._upsert(
            "permission_approvals", "approval_id", approval.approval_id, approval.as_dict()
        )

    def append_audit(self, record: AuditRecord) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO permission_audit (audit_id, timestamp, payload) "
                    "VALUES (?, ?, ?)",
                    (record.audit_id, record.timestamp, json.dumps(record.as_dict())),
                )
                conn.commit()
            finally:
                conn.close()

    def _upsert(self, table: str, key: str, value: str, payload: dict[str, Any]) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    f"INSERT OR REPLACE INTO {table} ({key}, payload) VALUES (?, ?)",
                    (value, json.dumps(payload)),
                )
                conn.commit()
            finally:
                conn.close()
