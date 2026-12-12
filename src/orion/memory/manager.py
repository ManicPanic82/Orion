"""Memory manager for Orion."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orion.memory.embeddings import (
    EmbeddingProvider,
    HashedNgramEmbedder,
    cosine_similarity,
)
from orion.memory.models import MemoryCategory, MemoryRecord, MemorySensitivity, MemoryState
from orion.memory.store import MemoryStore

SECRET_PATTERNS = [
    re.compile(r"password\s*[:=]", re.I),
    re.compile(r"api[_-]?key\s*[:=]", re.I),
    re.compile(r"bearer\s+[a-z0-9._-]+", re.I),
    re.compile(r"sk-[a-z0-9]{10,}", re.I),
    re.compile(r"token\s*[:=]\s*\S{8,}", re.I),
]

_AUTO_MEMORY_PATTERNS: tuple[tuple[re.Pattern[str], MemoryCategory], ...] = (
    (
        re.compile(r"^\s*(?:please\s+)?remember(?:\s+that)?\s*[:,-]?\s+(.+)$", re.I),
        MemoryCategory.FACT,
    ),
    (re.compile(r"^\s*(?:note\s+that)\s*[:,-]?\s+(.+)$", re.I), MemoryCategory.FACT),
    (re.compile(r"^\s*(my\s+favou?rite\s+.+?\s+is\s+.+)$", re.I), MemoryCategory.PREFERENCE),
    (re.compile(r"^\s*(i\s+prefer\s+.+)$", re.I), MemoryCategory.PREFERENCE),
)

# Hybrid recall bounds: scan at most this many recent eligible memories for the
# vector ranking, and fuse ranks with reciprocal-rank fusion (k = 60).
_MAX_VECTOR_SCAN = 500
_RRF_K = 60


class SensitiveContentError(ValueError):
    """Raised when memory content appears to contain secrets."""


class MemoryManager:
    def __init__(
        self,
        store: MemoryStore,
        *,
        capture_enabled: bool = True,
        excluded_scopes: set[str] | None = None,
        settings_path: str | Path | None = None,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self.store = store
        self.embedder = embedder or HashedNgramEmbedder()
        self._last_embedding_error: str | None = None
        self.capture_enabled = capture_enabled
        self.excluded_scopes: set[str] = set(excluded_scopes or set())
        self._settings_path = Path(settings_path) if settings_path is not None else None
        self._lock = threading.RLock()
        if self._settings_path is not None and self._settings_path.exists():
            try:
                payload = json.loads(self._settings_path.read_text(encoding="utf-8"))
                self.capture_enabled = bool(payload.get("capture_enabled", capture_enabled))
                self.excluded_scopes = {
                    str(scope)
                    for scope in payload.get("excluded_scopes", ())
                    if isinstance(scope, str) and scope
                }
            except Exception:
                # Corrupt settings must not widen exclusions or capture.
                self.capture_enabled = False
                self.excluded_scopes = set()

    def _save_settings(self) -> None:
        if self._settings_path is None:
            return
        with self._lock:
            payload = {
                "schema_version": 1,
                "capture_enabled": self.capture_enabled,
                "excluded_scopes": sorted(self.excluded_scopes),
            }
            self._settings_path.parent.mkdir(parents=True, exist_ok=True)
            self._settings_path.write_text(
                json.dumps(payload, sort_keys=True, ensure_ascii=False), encoding="utf-8"
            )

    def _check_sensitive(self, content: str) -> None:
        for pat in SECRET_PATTERNS:
            if pat.search(content):
                raise SensitiveContentError("content appears to contain a secret")

    def create_memory(
        self,
        content: str,
        *,
        category: MemoryCategory | str = MemoryCategory.FACT,
        provenance: str = "",
        source: str = "",
        scope: str = "global",
        project_id: str | None = None,
        confidence: float = 1.0,
        sensitivity: MemorySensitivity | str = MemorySensitivity.NORMAL,
        valid_until: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryRecord:
        if scope in self.excluded_scopes:
            raise ValueError(f"scope {scope!r} is excluded")
        if not self.capture_enabled:
            raise RuntimeError("memory capture is paused")
        self._check_sensitive(content)
        if isinstance(category, str):
            category = MemoryCategory(category)
        if isinstance(sensitivity, str):
            sensitivity = MemorySensitivity(sensitivity)
        record = MemoryRecord(
            category=category,
            content=content,
            provenance=provenance,
            source=source,
            scope=scope,
            project_id=project_id,
            confidence=confidence,
            sensitivity=sensitivity,
            valid_until=valid_until,
            metadata=dict(metadata or {}),
        )
        self.store.save(record)
        self._embed_and_store(record)
        return record

    def get(self, memory_id: str) -> MemoryRecord | None:
        return self.store.get(memory_id)

    def update(self, memory_id: str, **changes: Any) -> MemoryRecord:
        record = self.store.get(memory_id)
        if record is None:
            raise KeyError(f"memory not found: {memory_id}")
        if record.state is MemoryState.DELETED:
            raise ValueError("cannot update deleted memory")
        if "content" in changes:
            self._check_sensitive(str(changes["content"]))
        for key, value in changes.items():
            if hasattr(record, key):
                setattr(record, key, value)
        if "category" in changes and isinstance(changes["category"], str):
            record.category = MemoryCategory(changes["category"])
        if "sensitivity" in changes and isinstance(changes["sensitivity"], str):
            record.sensitivity = MemorySensitivity(changes["sensitivity"])
        import datetime as _dt

        record.verified_at = _dt.datetime.now(_dt.UTC).isoformat()
        self.store.save(record)
        self._embed_and_store(record)
        return record

    def delete(self, memory_id: str, *, hard: bool = False) -> bool:
        return self.store.delete(memory_id, hard=hard)

    def supersede(self, old_id: str, new_record: MemoryRecord) -> MemoryRecord:
        old = self.store.get(old_id)
        if old is None:
            raise KeyError(f"memory not found: {old_id}")
        old.state = MemoryState.SUPERSEDED
        old.superseded_by = new_record.memory_id
        self.store.save(old)
        self.store.save(new_record)
        self._embed_and_store(new_record)
        return new_record

    def search(self, query: str = "", **kwargs: Any) -> list[MemoryRecord]:
        # Honour exclusions.
        results = self.store.search(query, **kwargs)
        return [
            r
            for r in results
            if r.scope not in self.excluded_scopes
            and r.state not in (MemoryState.DELETED, MemoryState.EXCLUDED)
        ]

    def _eligible(self, record: MemoryRecord) -> bool:
        """A memory may be recalled only when it is active, visible and non-secret."""
        if record.scope in self.excluded_scopes:
            return False
        if record.state in (
            MemoryState.DELETED,
            MemoryState.EXCLUDED,
            MemoryState.SUPERSEDED,
        ):
            return False
        if record.sensitivity is MemorySensitivity.SECRET:
            return False
        return not record.is_expired()

    @property
    def embedding_status(self) -> dict[str, str | bool]:
        """Expose the active provider and its most recent failure honestly."""
        return {
            "provider": self.embedder.name,
            "available": self._last_embedding_error is None,
            "last_error": self._last_embedding_error or "",
        }

    def _embed_and_store(self, record: MemoryRecord) -> bool:
        """Store an embedding when possible; lexical memory remains available on failure."""
        try:
            vector = self.embedder.embed(record.content)
            self.store.save_embedding(record.memory_id, self.embedder.name, vector)
        except Exception as exc:
            self._last_embedding_error = f"{type(exc).__name__}: {exc}"
            return False
        self._last_embedding_error = None
        return True

    def reembed_missing(self, *, limit: int = 100) -> dict[str, int]:
        """Incrementally embed eligible memories missing the active provider vector.

        This is safe to call repeatedly: vectors are namespaced by provider name,
        so switching providers never reinterprets vectors produced by another
        model. A failed embedding raises and leaves already completed rows intact.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        stored = self.store.load_embeddings(self.embedder.name)
        pending = [
            record
            for record in self.store.list_all()
            if self._eligible(record) and record.memory_id not in stored
        ]
        pending.sort(key=lambda record: record.created_at)
        batch = pending[:limit]
        embedded = 0
        for record in batch:
            try:
                vector = self.embedder.embed(record.content)
                self.store.save_embedding(record.memory_id, self.embedder.name, vector)
            except Exception as exc:
                self._last_embedding_error = f"{type(exc).__name__}: {exc}"
                raise
            self._last_embedding_error = None
            embedded += 1
        return {
            "embedded": embedded,
            "remaining": max(0, len(pending) - embedded),
        }

    def _vector_candidates(self, *, project_id: str | None = None) -> list[MemoryRecord]:
        records = [
            record
            for record in self.store.list_all()
            if self._eligible(record) and (project_id is None or record.project_id == project_id)
        ]
        records.sort(key=lambda record: record.created_at, reverse=True)
        return records[:_MAX_VECTOR_SCAN]

    def search_hybrid(
        self, query: str, *, limit: int = 10, project_id: str | None = None
    ) -> list[MemoryRecord]:
        """Fuse FTS5 BM25 ranks with embedding similarity (reciprocal-rank fusion)."""
        text = str(query or "").strip()
        if not text or limit <= 0:
            return []
        lexical = [
            record
            for record, _score in self.store.search_ranked(
                text,
                project_id=project_id,
                exclude_secret=True,
                limit=max(limit * 4, 20),
            )
            if self._eligible(record)
        ]
        try:
            query_vector = self.embedder.embed(text)
        except Exception as exc:
            self._last_embedding_error = f"{type(exc).__name__}: {exc}"
            return lexical[:limit]
        self._last_embedding_error = None
        stored = self.store.load_embeddings(self.embedder.name)
        scored: list[tuple[MemoryRecord, float]] = []
        for record in self._vector_candidates(project_id=project_id):
            try:
                vector = stored.get(record.memory_id) or self.embedder.embed(record.content)
            except Exception as exc:
                self._last_embedding_error = f"{type(exc).__name__}: {exc}"
                continue
            score = cosine_similarity(query_vector, vector)
            if score > 0.0:
                scored.append((record, score))
        scored.sort(key=lambda item: item[1], reverse=True)

        fused: dict[str, float] = {}
        records: dict[str, MemoryRecord] = {}
        for rank, record in enumerate(lexical, start=1):
            fused[record.memory_id] = fused.get(record.memory_id, 0.0) + 1.0 / (_RRF_K + rank)
            records[record.memory_id] = record
        for rank, (record, _score) in enumerate(scored[:_MAX_VECTOR_SCAN], start=1):
            fused[record.memory_id] = fused.get(record.memory_id, 0.0) + 1.0 / (_RRF_K + rank)
            records[record.memory_id] = record
        ordered = sorted(fused.items(), key=lambda item: item[1], reverse=True)
        return [records[memory_id] for memory_id, _score in ordered[:limit]]

    def consolidate(self, *, threshold: float = 0.92) -> int:
        """Supersede near-duplicate active memories, keeping the strongest.

        Only eligible, non-secret records are compared by embedding cosine.
        The kept record has the highest confidence, then the newest timestamp.
        Returns the number of records superseded.
        """
        records = [record for record in self.store.list_all() if self._eligible(record)]
        records.sort(key=lambda record: record.created_at, reverse=True)
        records = records[:_MAX_VECTOR_SCAN]
        if len(records) < 2:
            return 0
        stored = self.store.load_embeddings(self.embedder.name)
        try:
            vectors = {
                record.memory_id: (
                    stored.get(record.memory_id) or self.embedder.embed(record.content)
                )
                for record in records
            }
        except Exception as exc:
            self._last_embedding_error = f"{type(exc).__name__}: {exc}"
            return 0
        self._last_embedding_error = None
        records.sort(key=lambda record: (record.confidence, record.created_at), reverse=True)
        kept: list[MemoryRecord] = []
        superseded = 0
        for record in records:
            duplicate = next(
                (
                    other
                    for other in kept
                    if cosine_similarity(vectors[record.memory_id], vectors[other.memory_id])
                    >= threshold
                ),
                None,
            )
            if duplicate is None:
                kept.append(record)
                continue
            record.state = MemoryState.SUPERSEDED
            record.superseded_by = duplicate.memory_id
            self.store.save(record)
            self.store.save_embedding(
                record.memory_id, self.embedder.name, vectors[record.memory_id]
            )
            superseded += 1
        return superseded

    @staticmethod
    def _reference_time(record: MemoryRecord) -> datetime | None:
        """The moment confidence decay starts from: verification, else creation."""
        raw = record.verified_at or record.created_at
        try:
            parsed = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            return None
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed

    def decay_confidence(
        self,
        *,
        half_life_days: float = 90.0,
        floor: float = 0.1,
        now: datetime | None = None,
    ) -> int:
        """Age unverified active memories toward a confidence floor.

        Confidence halves every ``half_life_days`` since the record was last
        verified (or created). Records marked ``pinned`` in metadata, and
        records that are not eligible for recall, are left untouched. The
        floor prevents a stale-but-valid memory from disappearing entirely.
        Returns the number of records whose confidence changed.
        """
        if half_life_days <= 0:
            raise ValueError("half_life_days must be positive")
        if not 0.0 <= floor < 1.0:
            raise ValueError("floor must be between 0 and 1")
        moment = now or datetime.now(UTC)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        changed = 0
        with self._lock:
            for record in self.store.list_all():
                if not self._eligible(record) or record.metadata.get("pinned") is True:
                    continue
                reference = self._reference_time(record)
                if reference is None:
                    # Unparseable timestamps must not be treated as brand new.
                    continue
                age_days = max(0.0, (moment - reference).total_seconds() / 86_400.0)
                if age_days <= 0.0:
                    continue
                decayed = max(
                    floor, float(record.confidence) * (0.5 ** (age_days / half_life_days))
                )
                if decayed >= record.confidence - 1e-9:
                    continue
                record.confidence = round(decayed, 6)
                self.store.save(record)
                changed += 1
        return changed

    def retrieve_for_prompt(
        self,
        query: str,
        *,
        project_id: str | None = None,
        limit: int = 6,
        max_chars: int = 2_000,
    ) -> list[MemoryRecord]:
        """Retrieve ranked, non-secret, non-excluded memories within a prompt budget."""
        if limit <= 0 or max_chars <= 0 or not query.strip():
            return []
        fetch_limit = max(limit * 3, limit)
        ranked = self.search_hybrid(query, project_id=project_id, limit=fetch_limit)
        selected: list[MemoryRecord] = []
        used = 0
        for record in ranked:
            cost = len(record.content) + len(record.category.value) + len(record.scope) + 24
            if selected and used + cost > max_chars:
                continue
            selected.append(record)
            used += cost
            if len(selected) >= limit:
                break
        return selected

    @staticmethod
    def format_memory_context(records: Sequence[MemoryRecord], *, max_chars: int = 2_000) -> str:
        """Render retrieved memories into a compact, provenance-labelled prompt block."""
        if not records or max_chars <= 0:
            return ""
        lines: list[str] = []
        used = 0
        for record in records:
            source_label = record.provenance or record.source or "user"
            line = f"- [{record.category.value} | {record.scope} | {source_label}] {record.content}"
            if len(line) > max_chars:
                line = line[: max(0, max_chars - 3)].rstrip() + "..."
            cost = len(line) + (1 if lines else 0)
            if lines and used + cost > max_chars:
                break
            lines.append(line)
            used += cost
        return "\n".join(lines)

    def extract_and_store_from_text(
        self,
        text: str,
        *,
        provenance: str = "resident-chat",
        scope: str = "global",
    ) -> MemoryRecord | None:
        """Extract an explicit remember/preference statement from user text safely."""
        if not self.capture_enabled or scope in self.excluded_scopes:
            return None
        cleaned = " ".join(text.strip().split())
        if not cleaned or len(cleaned) > 500:
            return None
        for pattern, category in _AUTO_MEMORY_PATTERNS:
            match = pattern.match(cleaned)
            if not match:
                continue
            candidate = match.group(1).strip().rstrip(".") + "."
            if len(candidate) < 6:
                return None
            existing = self.search(candidate, scope=scope, limit=3)
            if any(r.content.strip().lower() == candidate.lower() for r in existing):
                return None
            try:
                return self.create_memory(
                    candidate,
                    category=category,
                    provenance=provenance,
                    source="auto_chat",
                    scope=scope,
                    confidence=0.85,
                )
            except SensitiveContentError:
                return None
        return None

    def list_all(self, **kwargs: Any) -> list[MemoryRecord]:
        results = self.store.list_all(**kwargs)
        return [r for r in results if r.scope not in self.excluded_scopes]

    def exclude_scope(self, scope: str) -> None:
        with self._lock:
            self.excluded_scopes.add(scope)
        self._save_settings()

    def include_scope(self, scope: str) -> None:
        with self._lock:
            self.excluded_scopes.discard(scope)
        self._save_settings()

    def pause_capture(self) -> None:
        with self._lock:
            self.capture_enabled = False
        self._save_settings()

    def resume_capture(self) -> None:
        with self._lock:
            self.capture_enabled = True
        self._save_settings()

    def export(self) -> list[dict[str, Any]]:
        return [r.as_dict() for r in self.list_all(include_deleted=True)]

    def backup(self, destination: Any) -> None:
        self.store.backup(destination)

    def restore(self, source: Any) -> None:
        self.store.restore(source)
