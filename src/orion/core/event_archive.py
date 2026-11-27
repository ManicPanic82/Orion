"""Versioned SQLite archive of Orion Core event notifications.

The archive is append-oriented and durable: standalone Core publishes events to
it so they survive a Core restart. It is **not** a second source of truth. Core
tasks, approvals, grants, profiles and learning records remain authoritative in
their own SQLite stores; the event archive is for notifications, diagnostics and
export only. A reconnecting client still reloads the authoritative snapshot and
treats events as at-least-once notifications.

Payloads are the fields already present on :class:`~orion.core.events.OrionEvent`.
Secret-like and raw-prompt fields are replaced with ``[REDACTED]`` before a row
is written, so credentials are not persisted as event noise. Writes fail closed
with :class:`EventArchiveError` when the archive is configured but cannot record
an event; events are never silently dropped.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from orion.core.events import OrionEvent

__all__ = ["SCHEMA_VERSION", "EventArchive", "EventArchiveError"]

SCHEMA_VERSION = 1

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS event_archive_schema_migrations (
    version INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS events (
    sequence INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""

_SECRET_PARTS = (
    "password",
    "passwd",
    "token",
    "secret",
    "api_key",
    "apikey",
    "credential",
    "authorization",
    "bearer",
)
_RAW_PROMPT_KEYS = frozenset(
    {"prompt", "request", "objective", "raw_input", "user_input", "message_text"}
)


class EventArchiveError(RuntimeError):
    """The event archive is unavailable, corrupt or was given an invalid event."""


def _is_sensitive_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    normalised = key.lower().replace("-", "_")
    return any(part in normalised for part in _SECRET_PARTS) or normalised in _RAW_PROMPT_KEYS


def _scrub(value: Any) -> Any:
    """Redact secrets and raw prompts before anything touches durable storage."""
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _is_sensitive_key(key) else _scrub(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    return value


def _dumps(payload: dict[str, Any]) -> str:
    try:
        return json.dumps(_scrub(payload), sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        raise EventArchiveError(
            f"event payload is not JSON-serializable ({type(error).__name__})"
        ) from None


def _validate(event: OrionEvent) -> str:
    if not isinstance(event, OrionEvent):
        raise EventArchiveError("event archive requires an OrionEvent")
    if not isinstance(event.event_id, str) or not event.event_id.strip():
        raise EventArchiveError("event archive requires a non-empty event_id")
    if (
        not isinstance(event.sequence, int)
        or isinstance(event.sequence, bool)
        or event.sequence < 1
    ):
        raise EventArchiveError("event archive requires a positive sequence")
    if not isinstance(event.type, str) or not event.type:
        raise EventArchiveError("event archive requires a non-empty event type")
    if not isinstance(event.timestamp, datetime):
        raise EventArchiveError("event archive requires a datetime timestamp")
    if not isinstance(event.payload, dict):
        raise EventArchiveError("event archive requires a dict payload")
    return _dumps(event.payload)


class EventArchive:
    """Append-only, restart-durable notification archive backed by SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self.journal_mode = "unknown"
        self._open()
        self._migrate()

    def _open(self) -> None:
        try:
            conn = sqlite3.connect(
                str(self.db_path), check_same_thread=False, timeout=30.0, isolation_level=None
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 30000")
            row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
        except sqlite3.Error as error:
            raise EventArchiveError(
                f"event archive could not be opened ({type(error).__name__})"
            ) from None
        self.journal_mode = str(row[0]).lower() if row else "unknown"
        self._conn = conn

    def _migrate(self) -> None:
        conn = self._require_open()
        try:
            conn.executescript(_SCHEMA_V1)
            applied = {
                int(row[0])
                for row in conn.execute("SELECT version FROM event_archive_schema_migrations")
            }
            unknown = applied - {SCHEMA_VERSION}
            if unknown:
                raise EventArchiveError(
                    "unknown event archive schema version(s): "
                    + ", ".join(str(version) for version in sorted(unknown))
                )
            conn.execute(
                "INSERT OR IGNORE INTO event_archive_schema_migrations(version) VALUES (?)",
                (SCHEMA_VERSION,),
            )
        except sqlite3.Error as error:
            raise EventArchiveError(
                f"event archive migration failed ({type(error).__name__})"
            ) from None

    def _require_open(self) -> sqlite3.Connection:
        if self._conn is None:
            raise EventArchiveError("event archive is closed")
        return self._conn

    def append(self, event: OrionEvent) -> None:
        """Append one event transactionally; duplicates by id are a no-op.

        A different event reusing an existing id or sequence is a conflict and
        fails closed, because silently ignoring it would drop a notification.
        """
        payload = _validate(event)
        with self._lock:
            conn = self._require_open()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT sequence, event_id FROM events WHERE event_id = ? OR sequence = ?",
                    (event.event_id, event.sequence),
                ).fetchone()
                if row is not None:
                    if row["event_id"] == event.event_id and row["sequence"] == event.sequence:
                        conn.execute("ROLLBACK")
                        return
                    raise EventArchiveError("event archive id/sequence conflict")
                conn.execute(
                    "INSERT INTO events (sequence, event_id, type, timestamp, payload) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        event.sequence,
                        event.event_id,
                        event.type,
                        event.timestamp.isoformat(),
                        payload,
                    ),
                )
                conn.execute("COMMIT")
            except Exception as error:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                if isinstance(error, EventArchiveError):
                    raise
                raise EventArchiveError(
                    f"event archive append failed ({type(error).__name__})"
                ) from None

    def since(self, after: int, limit: int = 100) -> tuple[OrionEvent, ...]:
        """Return archived events with ``sequence > after``, oldest first, bounded."""
        if not isinstance(after, int) or isinstance(after, bool) or after < 0:
            raise EventArchiveError("after must be a non-negative integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise EventArchiveError("limit must be a positive integer")
        with self._lock:
            conn = self._require_open()
            try:
                rows = conn.execute(
                    "SELECT sequence, event_id, type, timestamp, payload FROM events "
                    "WHERE sequence > ? ORDER BY sequence ASC LIMIT ?",
                    (after, limit),
                ).fetchall()
            except sqlite3.Error as error:
                raise EventArchiveError(
                    f"event archive query failed ({type(error).__name__})"
                ) from None
            events: list[OrionEvent] = []
            for row in rows:
                try:
                    payload = json.loads(row["payload"])
                    timestamp = datetime.fromisoformat(row["timestamp"])
                except (TypeError, ValueError):
                    raise EventArchiveError("event archive contains a corrupt row") from None
                if not isinstance(payload, dict):
                    raise EventArchiveError("event archive contains a corrupt payload")
                events.append(
                    OrionEvent(
                        event_id=row["event_id"],
                        sequence=row["sequence"],
                        type=row["type"],
                        payload=payload,
                        timestamp=timestamp,
                    )
                )
            return tuple(events)

    def latest_sequence(self) -> int:
        """Return the highest archived sequence, or 0 for an empty archive."""
        with self._lock:
            conn = self._require_open()
            try:
                row = conn.execute("SELECT COALESCE(MAX(sequence), 0) FROM events").fetchone()
            except sqlite3.Error as error:
                raise EventArchiveError(
                    f"event archive query failed ({type(error).__name__})"
                ) from None
            return int(row[0])

    def count(self) -> int:
        """Return the number of archived events."""
        with self._lock:
            conn = self._require_open()
            try:
                row = conn.execute("SELECT COUNT(*) FROM events").fetchone()
            except sqlite3.Error as error:
                raise EventArchiveError(
                    f"event archive query failed ({type(error).__name__})"
                ) from None
            return int(row[0])

    def close(self) -> None:
        """Close the archive. Instances are not reopenable after this call."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> EventArchive:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
