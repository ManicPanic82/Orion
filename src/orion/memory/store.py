"""SQLite-backed memory store with migrations."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orion.memory.models import MemoryCategory, MemoryRecord, MemorySensitivity, MemoryState

SCHEMA_VERSION = 3

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")

_CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS memories (
    memory_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    provenance TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'global',
    project_id TEXT,
    confidence REAL NOT NULL DEFAULT 1.0,
    sensitivity TEXT NOT NULL DEFAULT 'normal',
    state TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    verified_at TEXT,
    valid_from TEXT,
    valid_until TEXT,
    superseded_by TEXT,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_memories_state_created ON memories(state, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_memories_scope_created ON memories(scope, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_memories_category_created ON memories(category, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_memories_project_created ON memories(project_id, created_at DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    memory_id UNINDEXED,
    content,
    provenance,
    category,
    tokenize='porter unicode61'
);
CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    vector TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class MemoryStore:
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
                    """INSERT INTO memories_fts(memory_id, content, provenance, category)
                    SELECT m.memory_id, m.content, m.provenance, m.category
                    FROM memories AS m
                    WHERE NOT EXISTS (
                        SELECT 1 FROM memories_fts AS f WHERE f.memory_id = m.memory_id
                    )"""
                )
                cur.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)", (SCHEMA_VERSION,)
                )
                conn.commit()
            finally:
                conn.close()

    def close(self) -> None:
        pass

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def save(self, record: MemoryRecord) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """INSERT OR REPLACE INTO memories
                    (memory_id, category, content, provenance, source, scope,
                     project_id, confidence,
                     sensitivity, state, created_at, verified_at, valid_from, valid_until,
                     superseded_by, metadata)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        record.memory_id,
                        record.category.value,
                        record.content,
                        record.provenance,
                        record.source,
                        record.scope,
                        record.project_id,
                        float(record.confidence),
                        record.sensitivity.value,
                        record.state.value,
                        record.created_at,
                        record.verified_at,
                        record.valid_from,
                        record.valid_until,
                        record.superseded_by,
                        json.dumps(record.metadata),
                    ),
                )
                conn.execute("DELETE FROM memories_fts WHERE memory_id=?", (record.memory_id,))
                conn.execute(
                    """INSERT INTO memories_fts(memory_id, content, provenance, category)
                    VALUES (?,?,?,?)""",
                    (
                        record.memory_id,
                        record.content,
                        record.provenance,
                        record.category.value,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

    def get(self, memory_id: str) -> MemoryRecord | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM memories WHERE memory_id=?", (memory_id,)
                ).fetchone()
                return self._row_to_record(row) if row else None
            finally:
                conn.close()

    def delete(self, memory_id: str, *, hard: bool = False) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                if hard:
                    cur = conn.execute("DELETE FROM memories WHERE memory_id=?", (memory_id,))
                    conn.execute("DELETE FROM memories_fts WHERE memory_id=?", (memory_id,))
                    conn.execute("DELETE FROM memory_embeddings WHERE memory_id=?", (memory_id,))
                else:
                    cur = conn.execute(
                        "UPDATE memories SET state='deleted' WHERE memory_id=?", (memory_id,)
                    )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def save_embedding(self, memory_id: str, model: str, vector: Sequence[float]) -> None:
        """Persist one embedding; the vector is stored as a JSON array."""
        payload = json.dumps([round(float(value), 6) for value in vector])
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """INSERT OR REPLACE INTO memory_embeddings
                    (memory_id, model, vector, updated_at) VALUES (?,?,?,?)""",
                    (memory_id, model, payload, datetime.now(UTC).isoformat()),
                )
                conn.commit()
            finally:
                conn.close()

    def load_embeddings(self, model: str) -> dict[str, tuple[float, ...]]:
        """Return every stored vector for ``model`` keyed by memory id."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT memory_id, vector FROM memory_embeddings WHERE model=?",
                    (model,),
                ).fetchall()
            finally:
                conn.close()
        embeddings: dict[str, tuple[float, ...]] = {}
        for row in rows:
            try:
                embeddings[row["memory_id"]] = tuple(
                    float(value) for value in json.loads(row["vector"])
                )
            except (TypeError, ValueError):
                continue
        return embeddings

    def delete_embedding(self, memory_id: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM memory_embeddings WHERE memory_id=?", (memory_id,))
                conn.commit()
            finally:
                conn.close()

    def list_all(self, *, include_deleted: bool = False) -> list[MemoryRecord]:
        with self._lock:
            conn = self._connect()
            try:
                if include_deleted:
                    rows = conn.execute("SELECT * FROM memories").fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memories WHERE state != 'deleted'"
                    ).fetchall()
                return [self._row_to_record(r) for r in rows]
            finally:
                conn.close()

    def search(
        self,
        query: str = "",
        *,
        scope: str | None = None,
        project_id: str | None = None,
        category: str | None = None,
        include_deleted: bool = False,
        include_expired: bool = False,
        include_superseded: bool = False,
        limit: int = 50,
    ) -> list[MemoryRecord]:
        clauses = []
        params: list[Any] = []
        if not include_deleted:
            clauses.append("state != 'deleted'")
        if not include_superseded:
            clauses.append("state != 'superseded'")
        if scope is not None:
            clauses.append("scope = ?")
            params.append(scope)
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if category is not None:
            clauses.append("category = ?")
            params.append(category)
        if query:
            clauses.append("(content LIKE ? OR provenance LIKE ? OR category LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like, like])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM memories{where} ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(sql, params).fetchall()
            finally:
                conn.close()
        records = [self._row_to_record(r) for r in rows]
        if not include_expired:
            records = [r for r in records if not r.is_expired()]
        return records

    def search_ranked(
        self,
        query: str,
        *,
        scope: str | None = None,
        project_id: str | None = None,
        category: str | None = None,
        include_deleted: bool = False,
        include_expired: bool = False,
        include_superseded: bool = False,
        exclude_secret: bool = True,
        limit: int = 10,
    ) -> list[tuple[MemoryRecord, float]]:
        """Return memories ranked by SQLite FTS5 BM25 relevance, with LIKE fallback."""
        tokens = _TOKEN_RE.findall(query or "")
        clauses = ["m.state != 'excluded'"]
        params: list[Any] = []
        if not include_deleted:
            clauses.append("m.state != 'deleted'")
        if not include_superseded:
            clauses.append("m.state != 'superseded'")
        if exclude_secret:
            clauses.append("m.sensitivity != 'secret'")
        if scope is not None:
            clauses.append("m.scope = ?")
            params.append(scope)
        if project_id is not None:
            clauses.append("m.project_id = ?")
            params.append(project_id)
        if category is not None:
            clauses.append("m.category = ?")
            params.append(category)

        rows: list[sqlite3.Row] = []
        if tokens:
            fts_expr = " OR ".join(f'"{tok}"' for tok in dict.fromkeys(tokens[:24]))
            where = " AND ".join(clauses)
            sql = (
                "SELECT m.*, (-bm25(memories_fts)) AS rank_score "
                "FROM memories_fts "
                "JOIN memories AS m ON m.memory_id = memories_fts.memory_id "
                f"WHERE memories_fts MATCH ? AND {where} "
                "ORDER BY bm25(memories_fts) ASC, m.confidence DESC, m.created_at DESC "
                "LIMIT ?"
            )
            with self._lock:
                conn = self._connect()
                try:
                    rows = conn.execute(sql, [fts_expr, *params, limit]).fetchall()
                finally:
                    conn.close()

        if rows:
            results: list[tuple[MemoryRecord, float]] = []
            for row in rows:
                record = self._row_to_record(row)
                if not include_expired and record.is_expired():
                    continue
                results.append((record, float(row["rank_score"])))
            if results:
                return results

        # Fallback to substring LIKE search for short/non-word queries.
        fallback = self.search(
            query,
            scope=scope,
            project_id=project_id,
            category=category,
            include_deleted=include_deleted,
            include_expired=include_expired,
            include_superseded=include_superseded,
            limit=limit,
        )
        filtered = [
            r
            for r in fallback
            if r.state is not MemoryState.EXCLUDED
            and (not exclude_secret or r.sensitivity is not MemorySensitivity.SECRET)
        ]
        return [(r, float(r.confidence)) for r in filtered]

    def _row_to_record(self, row: sqlite3.Row) -> MemoryRecord:
        import json as _json

        metadata = {}
        try:
            metadata = _json.loads(row["metadata"] or "{}")
        except _json.JSONDecodeError:
            metadata = {}
        return MemoryRecord(
            memory_id=row["memory_id"],
            category=MemoryCategory(row["category"]),
            content=row["content"],
            provenance=row["provenance"],
            source=row["source"],
            scope=row["scope"],
            project_id=row["project_id"],
            confidence=float(row["confidence"]),
            sensitivity=MemorySensitivity(row["sensitivity"]),
            state=MemoryState(row["state"]),
            created_at=row["created_at"],
            verified_at=row["verified_at"],
            valid_from=row["valid_from"],
            valid_until=row["valid_until"],
            superseded_by=row["superseded_by"],
            metadata=metadata,
        )

    def backup(self, destination: Any) -> None:
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src_conn = self._connect()
            dst_conn = sqlite3.connect(str(dest))
            try:
                src_conn.backup(dst_conn)
            finally:
                src_conn.close()
                dst_conn.close()

    def restore(self, source: Any) -> None:
        src = Path(source)
        if not src.exists():
            raise FileNotFoundError(str(src))
        with self._lock:
            import shutil

            shutil.copyfile(src, self.db_path)
        self._migrate()
