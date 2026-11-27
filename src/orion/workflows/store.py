"""Versioned SQLite persistence for workflow procedures, goals and triggers.

This store is the durable *state* of the workflow manager. It is deliberately
not an executor and not a permission source: every action still passes through
the same :class:`~orion.permissions.gateway.PermissionGateway`. Authorisation
records and briefings are append-oriented history; procedures, goals, triggers
and goal budgets are upserted by id so a restart restores the exact reviewed
state, including budget consumption and stop controls.

Loading is fail-closed: a corrupt row, an unknown schema version or an invalid
JSON document raises :class:`WorkflowStoreError` rather than silently starting
with an empty manager (which could lose a revoked review state).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

__all__ = ["SCHEMA_VERSION", "WorkflowStore", "WorkflowStoreError"]

SCHEMA_VERSION = 1

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS workflow_schema_migrations (
    version INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS workflow_objects (
    kind TEXT NOT NULL,
    object_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (kind, object_id)
);
CREATE TABLE IF NOT EXISTS workflow_authorizations (
    authorization_id TEXT PRIMARY KEY,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_briefings (
    briefing_id TEXT PRIMARY KEY,
    generated_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS workflow_authorizations_created
    ON workflow_authorizations(created_at);
"""


class WorkflowStoreError(RuntimeError):
    """The durable workflow state is unreadable or could not be written."""


def _as_record(raw: Any, label: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise WorkflowStoreError(f"{label}: expected a JSON object")
    return dict(raw)


def _dumps(payload: Mapping[str, Any], label: str) -> str:
    try:
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        raise WorkflowStoreError(
            f"{label}: payload is not JSON-serializable ({type(error).__name__})"
        ) from None


class WorkflowStore:
    """SQLite-backed durable state for one Orion Core data directory."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        try:
            self._conn = sqlite3.connect(
                str(self.db_path), check_same_thread=False, timeout=30.0, isolation_level=None
            )
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA busy_timeout = 30000")
            self._conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error as error:
            raise WorkflowStoreError(
                f"workflow store could not be opened ({type(error).__name__})"
            ) from None
        try:
            self._conn.executescript(_SCHEMA_V1)
            versions = {
                int(row[0])
                for row in self._conn.execute("SELECT version FROM workflow_schema_migrations")
            }
            if versions - {SCHEMA_VERSION} or any(version < SCHEMA_VERSION for version in versions):
                raise WorkflowStoreError(
                    "unsupported workflow schema version(s): "
                    + ", ".join(str(version) for version in sorted(versions))
                )
            self._conn.execute(
                "INSERT OR IGNORE INTO workflow_schema_migrations(version) VALUES (?)",
                (SCHEMA_VERSION,),
            )
        except sqlite3.Error as error:
            raise WorkflowStoreError(
                f"workflow store migration failed ({type(error).__name__})"
            ) from None

    # -- loading ----------------------------------------------------------

    def load_objects(self) -> dict[str, dict[str, dict[str, Any]]]:
        """Return ``{kind: {object_id: payload}}`` from durable state."""
        result: dict[str, dict[str, dict[str, Any]]] = {}
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT kind, object_id, payload FROM workflow_objects ORDER BY kind, object_id"
                ).fetchall()
            except sqlite3.Error as error:
                raise WorkflowStoreError(
                    f"workflow objects could not be read ({type(error).__name__})"
                ) from None
        for row in rows:
            label = f"workflow object {row['kind']}/{row['object_id']}"
            try:
                payload = json.loads(row["payload"])
            except (TypeError, ValueError) as error:
                raise WorkflowStoreError(
                    f"{label}: invalid JSON ({type(error).__name__})"
                ) from None
            result.setdefault(str(row["kind"]), {})[str(row["object_id"])] = _as_record(
                payload, label
            )
        return result

    def load_authorizations(self) -> list[dict[str, Any]]:
        """Return append-oriented authorisation records in creation order."""
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT payload FROM workflow_authorizations "
                    "ORDER BY created_at, authorization_id"
                ).fetchall()
            except sqlite3.Error as error:
                raise WorkflowStoreError(
                    f"workflow authorizations could not be read ({type(error).__name__})"
                ) from None
        return [_as_record(json.loads(row["payload"]), "workflow authorization") for row in rows]

    def load_briefings(self) -> list[dict[str, Any]]:
        """Return append-oriented daily briefings in generation order."""
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT payload FROM workflow_briefings ORDER BY generated_at, briefing_id"
                ).fetchall()
            except sqlite3.Error as error:
                raise WorkflowStoreError(
                    f"workflow briefings could not be read ({type(error).__name__})"
                ) from None
        return [_as_record(json.loads(row["payload"]), "workflow briefing") for row in rows]

    # -- writes -----------------------------------------------------------

    def save_object(self, kind: str, object_id: str, payload: Mapping[str, Any]) -> None:
        """Upsert one object; ``kind`` and ``object_id`` must be non-empty."""
        if not kind or not object_id:
            raise WorkflowStoreError("workflow object requires a kind and an object id")
        blob = _dumps(payload, f"workflow object {kind}/{object_id}")
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO workflow_objects(kind, object_id, payload) VALUES (?, ?, ?) "
                    "ON CONFLICT(kind, object_id) DO UPDATE SET payload=excluded.payload",
                    (kind, object_id, blob),
                )
            except sqlite3.Error as error:
                raise WorkflowStoreError(
                    f"workflow object could not be saved ({type(error).__name__})"
                ) from None

    def delete_object(self, kind: str, object_id: str) -> None:
        with self._lock:
            try:
                self._conn.execute(
                    "DELETE FROM workflow_objects WHERE kind=? AND object_id=?",
                    (kind, object_id),
                )
            except sqlite3.Error as error:
                raise WorkflowStoreError(
                    f"workflow object could not be deleted ({type(error).__name__})"
                ) from None

    def append_authorization(self, payload: Mapping[str, Any]) -> None:
        authorization_id = str(payload.get("authorization_id", ""))
        if not authorization_id:
            raise WorkflowStoreError("workflow authorization requires an authorization_id")
        blob = _dumps(payload, "workflow authorization")
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO workflow_authorizations"
                    "(authorization_id, subject_type, subject_id, created_at, payload) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        authorization_id,
                        str(payload.get("subject_type", "")),
                        str(payload.get("subject_id", "")),
                        str(payload.get("created_at", "")),
                        blob,
                    ),
                )
            except sqlite3.Error as error:
                raise WorkflowStoreError(
                    f"workflow authorization could not be saved ({type(error).__name__})"
                ) from None

    def append_briefing(self, payload: Mapping[str, Any]) -> None:
        briefing_id = str(payload.get("briefing_id", ""))
        if not briefing_id:
            raise WorkflowStoreError("workflow briefing requires a briefing_id")
        blob = _dumps(payload, "workflow briefing")
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO workflow_briefings"
                    "(briefing_id, generated_at, payload) VALUES (?, ?, ?)",
                    (briefing_id, str(payload.get("generated_at", "")), blob),
                )
            except sqlite3.Error as error:
                raise WorkflowStoreError(
                    f"workflow briefing could not be saved ({type(error).__name__})"
                ) from None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None  # type: ignore[assignment]
