"""SQLite-backed durable learning state for Orion Evolution.

Dataset versions, training runs, evaluations and promotion records are
provenance/metadata, not model weights. They must survive a Core restart and
must fail closed when the persisted state cannot be trusted. The schema is
versioned in the same way as the memory and permission stores.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from orion.learning.models import (
    DatasetVersion,
    EvaluationResult,
    PromotionRecord,
    TrainingRun,
)

SCHEMA_VERSION = 1

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS learning_datasets (
    dataset_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learning_runs (
    run_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learning_evaluations (
    evaluation_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learning_promotions (
    promotion_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
"""
_MIGRATIONS: dict[int, str] = {1: _SCHEMA_V1}

_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "token",
    "secret",
    "api_key",
    "apikey",
    "credential",
    "authorization",
)

T = TypeVar("T")


class LearningStateError(RuntimeError):
    """Persisted learning state is missing, corrupt, or from an unknown schema."""


@dataclass(slots=True)
class LearningState:
    """A consistent snapshot of the persisted learning state."""

    datasets: dict[str, DatasetVersion]
    runs: dict[str, TrainingRun]
    evaluations: dict[str, EvaluationResult]
    promotions: dict[str, PromotionRecord]


def _scrub(value: Any) -> Any:
    """Redact secret-like fields before anything touches durable storage."""
    if isinstance(value, dict):
        scrubbed: dict[str, Any] = {}
        for key, item in value.items():
            lowered = key.lower() if isinstance(key, str) else ""
            if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
                scrubbed[key] = "[REDACTED]"
            else:
                scrubbed[key] = _scrub(item)
        return scrubbed
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    return value


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(_scrub(payload), sort_keys=True, separators=(",", ":"))


class LearningStore:
    """Durable storage for learning provenance records."""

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
                # Namespaced migration ledger: other Orion stores share one
                # SQLite file and their own version rows must never make this
                # store skip creating its tables.
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS learning_schema_migrations "
                    "(version INTEGER PRIMARY KEY)"
                )
                applied = {
                    int(row[0])
                    for row in conn.execute("SELECT version FROM learning_schema_migrations")
                }
                unknown = applied - set(_MIGRATIONS)
                if unknown:
                    raise LearningStateError(
                        "unknown learning schema version(s): "
                        + ", ".join(str(v) for v in sorted(unknown))
                    )
                for version in sorted(_MIGRATIONS):
                    if version not in applied:
                        conn.executescript(_MIGRATIONS[version])
                        conn.execute(
                            "INSERT INTO learning_schema_migrations(version) VALUES (?)",
                            (version,),
                        )
                conn.commit()
            except sqlite3.Error as exc:
                raise LearningStateError(f"learning store migration failed: {exc}") from exc
            finally:
                conn.close()

    def close(self) -> None:
        """Connections are per-operation; kept for symmetry with other stores."""

    def __enter__(self) -> LearningStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def load(self) -> LearningState:
        """Load every record; one malformed row fails the whole snapshot."""
        with self._lock:
            conn = self._connect()
            try:
                return LearningState(
                    datasets=self._load_table(
                        conn, "learning_datasets", "dataset_id", DatasetVersion.from_dict
                    ),
                    runs=self._load_table(conn, "learning_runs", "run_id", TrainingRun.from_dict),
                    evaluations=self._load_table(
                        conn, "learning_evaluations", "evaluation_id", EvaluationResult.from_dict
                    ),
                    promotions=self._load_table(
                        conn, "learning_promotions", "promotion_id", PromotionRecord.from_dict
                    ),
                )
            except LearningStateError:
                raise
            except (sqlite3.Error, ValueError, TypeError, KeyError) as exc:
                raise LearningStateError(f"learning state is corrupt: {exc}") from exc
            finally:
                conn.close()

    @staticmethod
    def _load_table(
        conn: sqlite3.Connection, table: str, key: str, decoder: Callable[[dict[str, Any]], T]
    ) -> dict[str, T]:
        records: dict[str, T] = {}
        for row in conn.execute(f"SELECT {key}, payload FROM {table}"):
            payload = json.loads(row["payload"])
            if not isinstance(payload, dict):
                raise LearningStateError(f"stored {table} row is not an object")
            records[str(row[key])] = decoder(payload)
        return records

    def save_dataset(self, dataset: DatasetVersion) -> None:
        """Persist a dataset version; existing immutable records are never rewritten."""
        payload = _dumps(dataset.as_dict())
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT payload FROM learning_datasets WHERE dataset_id=?",
                    (dataset.dataset_id,),
                ).fetchone()
                if existing is not None and existing["payload"] != payload:
                    raise LearningStateError("dataset version is immutable")
                if existing is None:
                    conn.execute(
                        "INSERT INTO learning_datasets (dataset_id, payload) VALUES (?, ?)",
                        (dataset.dataset_id, payload),
                    )
                conn.commit()
            except sqlite3.Error as exc:
                raise LearningStateError(f"could not save dataset: {exc}") from exc
            finally:
                conn.close()

    def save_run(self, run: TrainingRun) -> None:
        self._upsert("learning_runs", "run_id", run.run_id, run.as_dict())

    def save_evaluation(self, evaluation: EvaluationResult) -> None:
        self._upsert(
            "learning_evaluations", "evaluation_id", evaluation.evaluation_id, evaluation.as_dict()
        )

    def save_promotion(self, promotion: PromotionRecord) -> None:
        self._upsert(
            "learning_promotions", "promotion_id", promotion.promotion_id, promotion.as_dict()
        )

    def _upsert(self, table: str, key: str, value: str, payload: dict[str, Any]) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    f"INSERT OR REPLACE INTO {table} ({key}, payload) VALUES (?, ?)",
                    (value, _dumps(payload)),
                )
                conn.commit()
            except sqlite3.Error as exc:
                raise LearningStateError(f"could not save {table}: {exc}") from exc
            finally:
                conn.close()
