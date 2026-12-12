"""Qt-free view model for the Memory page (Phase 6).

Every row is read from the real :class:`orion.memory.manager.MemoryManager`
backed by its SQLite store. The view model never invents a memory, never
reports a write as successful before the manager returned, and surfaces the
manager's own refusals (for example secret-like content) verbatim.

The page is a client: it may inspect, correct, delete and export the user's own
memories. It deliberately does not expose restore, because restoring a backup
overwrites the live store and belongs behind an explicit approval, not a
single-click control.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orion.memory.models import MemoryCategory, MemorySensitivity
from orion.ui.viewmodels.service_lookup import services_from_provider

__all__ = [
    "CATEGORY_CHOICES",
    "SENSITIVITY_CHOICES",
    "MemoryRow",
    "MemorySnapshot",
    "MemoryViewModel",
]

CATEGORY_CHOICES: tuple[str, ...] = tuple(category.value for category in MemoryCategory)
SENSITIVITY_CHOICES: tuple[str, ...] = tuple(item.value for item in MemorySensitivity)

_SUMMARY_LIMIT = 180
_DETAIL_LIMIT = 90
_DEFAULT_LIMIT = 200


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _short(identifier: str) -> str:
    return identifier[:8] if identifier else "(unknown)"


def _clip(text: str, limit: int) -> str:
    collapsed = " ".join(str(text).split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1] + "…"


@dataclass(frozen=True, slots=True)
class MemoryRow:
    """A single authoritative memory record, with its provenance intact."""

    memory_id: str
    category: str
    content: str
    provenance: str
    source: str
    scope: str
    project_id: str | None
    confidence: float
    sensitivity: str
    state: str
    created_at: str
    verified_at: str | None
    valid_until: str | None
    expired: bool

    @property
    def short_id(self) -> str:
        return _short(self.memory_id)

    def display(self) -> str:
        flags = []
        if self.state != "active":
            flags.append(self.state)
        if self.expired:
            flags.append("expired")
        suffix = f" ({', '.join(flags)})" if flags else ""
        lines = [
            f"{self.short_id}  category={self.category}  state={self.state}{suffix}",
            f"  {_clip(self.content, _SUMMARY_LIMIT) or '(empty)'}",
            f"  scope={self.scope}  sensitivity={self.sensitivity}"
            f"  confidence={self.confidence:.2f}",
        ]
        if self.provenance:
            lines.append(f"  provenance={_clip(self.provenance, _DETAIL_LIMIT)}")
        if self.source:
            lines.append(f"  source={_clip(self.source, _DETAIL_LIMIT)}")
        if self.project_id:
            lines.append(f"  project={self.project_id}")
        if self.valid_until:
            lines.append(f"  valid_until={self.valid_until}")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class MemorySnapshot:
    """What the page may render. ``error`` is surfaced, never hidden."""

    available: bool
    capture_enabled: bool
    excluded_scopes: tuple[str, ...]
    rows: tuple[MemoryRow, ...]
    error: str


class MemoryViewModel:
    """Reads and mutates memory through the Core-owned MemoryManager."""

    def __init__(self, manager: Any = None) -> None:
        self._manager = manager

    @classmethod
    def from_provider(cls, provider: Any) -> MemoryViewModel:
        return cls(_manager_from_provider(provider))

    @property
    def is_connected(self) -> bool:
        manager = self._manager
        return bool(
            manager is not None
            and callable(getattr(manager, "search", None))
            and callable(getattr(manager, "create_memory", None))
            and callable(getattr(manager, "delete", None))
        )

    @property
    def capture_enabled(self) -> bool:
        if not self.is_connected:
            return False
        return bool(getattr(self._manager, "capture_enabled", True))

    @property
    def embedding_status(self) -> dict[str, str | bool]:
        """Expose the active retrieval embedder without implying it is semantic."""
        if not self.is_connected:
            return {"provider": "unavailable", "available": False, "last_error": ""}
        status = getattr(self._manager, "embedding_status", {})
        if not isinstance(status, dict):
            return {"provider": "unknown", "available": False, "last_error": ""}
        return {
            "provider": str(status.get("provider", "unknown")),
            "available": bool(status.get("available", False)),
            "last_error": str(status.get("last_error", "")),
        }

    # -- reads -------------------------------------------------------------

    def snapshot(
        self,
        *,
        query: str = "",
        category: str = "",
        scope: str = "",
        include_superseded: bool = False,
        auto_only: bool = False,
        limit: int = _DEFAULT_LIMIT,
    ) -> MemorySnapshot:
        if not self.is_connected:
            return MemorySnapshot(
                available=False,
                capture_enabled=False,
                excluded_scopes=(),
                rows=(),
                error="Memory store is not connected. No memories are shown.",
            )
        try:
            records = self._manager.search(
                query.strip(),
                scope=scope.strip() or None,
                category=category.strip() or None,
                include_superseded=include_superseded,
                limit=limit,
            )
            if auto_only:
                records = [
                    record
                    for record in records
                    if str(getattr(record, "source", "")) == "auto_chat"
                ]
            rows = tuple(self._row(record) for record in records)
            excluded = tuple(
                sorted(str(item) for item in getattr(self._manager, "excluded_scopes", ()))
            )
        except Exception as exc:
            # A failed read is a failure, never an empty healthy state.
            return MemorySnapshot(
                available=True,
                capture_enabled=self.capture_enabled,
                excluded_scopes=(),
                rows=(),
                error=f"Memory could not be read: {exc}",
            )
        return MemorySnapshot(
            available=True,
            capture_enabled=self.capture_enabled,
            excluded_scopes=excluded,
            rows=rows,
            error="",
        )

    # -- writes ------------------------------------------------------------

    def create(
        self,
        content: str,
        *,
        category: str = MemoryCategory.FACT.value,
        scope: str = "global",
        provenance: str = "",
    ) -> str:
        if not self.is_connected:
            return "Cannot create a memory: the memory store is not connected."
        text = content.strip()
        if not text:
            return "Memory was not created: content is empty."
        try:
            record = self._manager.create_memory(
                text,
                category=category or MemoryCategory.FACT.value,
                scope=scope.strip() or "global",
                provenance=provenance.strip(),
            )
        except Exception as exc:
            return f"Memory was not created: {exc}"
        return f"Created memory {_short(str(getattr(record, 'memory_id', '')))}."

    def update(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        category: str | None = None,
        scope: str | None = None,
        provenance: str | None = None,
        sensitivity: str | None = None,
    ) -> str:
        if not self.is_connected:
            return f"Cannot update {_short(memory_id)}: the memory store is not connected."
        changes: dict[str, Any] = {}
        if content is not None:
            text = content.strip()
            if not text:
                return f"Memory {_short(memory_id)} was not updated: content is empty."
            changes["content"] = text
        if category:
            changes["category"] = category
        if scope is not None and scope.strip():
            changes["scope"] = scope.strip()
        if provenance is not None:
            changes["provenance"] = provenance.strip()
        if sensitivity:
            changes["sensitivity"] = sensitivity
        if not changes:
            return "No changes to save."
        try:
            self._manager.update(memory_id, **changes)
        except Exception as exc:
            return f"Memory {_short(memory_id)} was not updated: {exc}"
        return f"Updated memory {_short(memory_id)}."

    def delete(self, memory_id: str, *, hard: bool = False) -> str:
        if not self.is_connected:
            return f"Cannot delete {_short(memory_id)}: the memory store is not connected."
        try:
            changed = self._manager.delete(memory_id, hard=hard)
        except Exception as exc:
            verb = "permanently delete" if hard else "delete"
            return f"Could not {verb} {_short(memory_id)}: {exc}"
        if not changed:
            return f"Memory {_short(memory_id)} was not found; nothing was deleted."
        if hard:
            return f"Permanently deleted memory {_short(memory_id)}."
        return f"Deleted memory {_short(memory_id)}."

    def exclude_scope(self, scope: str) -> str:
        manager = self._manager
        if manager is None:
            return "No memory manager is connected."
        scope = scope.strip()
        if not scope:
            return "Enter a scope name."
        try:
            manager.exclude_scope(scope)
            return f"Scope {scope!r} excluded from capture and retrieval."
        except Exception as exc:
            return f"Could not exclude scope: {type(exc).__name__}"

    def include_scope(self, scope: str) -> str:
        manager = self._manager
        if manager is None:
            return "No memory manager is connected."
        scope = scope.strip()
        if not scope:
            return "Enter a scope name."
        try:
            manager.include_scope(scope)
            return f"Scope {scope!r} included again."
        except Exception as exc:
            return f"Could not include scope: {type(exc).__name__}"

    def set_capture(self, enabled: bool) -> str:
        if not self.is_connected:
            return "Cannot change memory capture: the memory store is not connected."
        try:
            if enabled:
                self._manager.resume_capture()
            else:
                self._manager.pause_capture()
        except Exception as exc:
            return f"Could not change memory capture: {exc}"
        return "Memory capture resumed." if enabled else "Memory capture paused."

    def consolidate(self, threshold: float = 0.92) -> str:
        """Supersede near-duplicate active memories and report what happened."""
        if not self.is_connected:
            return "Cannot consolidate: the memory store is not connected."
        consolidator = getattr(self._manager, "consolidate", None)
        if not callable(consolidator):
            return "Consolidation is not supported by this memory service."
        try:
            superseded = int(consolidator(threshold=threshold))
        except Exception as exc:
            return f"Consolidation failed: {exc}"
        if superseded:
            return f"Consolidated {superseded} duplicate memories."
        return "No near-duplicate memories were found."

    def export_to(self, destination: str | Path) -> str:
        """Write every stored memory, including deleted ones, as JSON.

        The destination is chosen by the user in a save dialog; this method
        performs no discovery and writes nowhere else.
        """
        if not self.is_connected:
            return "Cannot export memory: the memory store is not connected."
        path = Path(destination)
        try:
            records = self._manager.export()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(records, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            return f"Could not export memory: {exc}"
        return f"Exported {len(records)} memories to {path}."

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _row(record: Any) -> MemoryRow:
        valid_until = getattr(record, "valid_until", None)
        is_expired = getattr(record, "is_expired", None)
        return MemoryRow(
            memory_id=str(getattr(record, "memory_id", "")),
            category=_text(getattr(record, "category", "")),
            content=str(getattr(record, "content", "")),
            provenance=str(getattr(record, "provenance", "")),
            source=str(getattr(record, "source", "")),
            scope=str(getattr(record, "scope", "")),
            project_id=getattr(record, "project_id", None),
            confidence=float(getattr(record, "confidence", 0.0)),
            sensitivity=_text(getattr(record, "sensitivity", "")),
            state=_text(getattr(record, "state", "")),
            created_at=str(getattr(record, "created_at", "")),
            verified_at=getattr(record, "verified_at", None),
            valid_until=str(valid_until) if valid_until is not None else None,
            expired=bool(is_expired()) if callable(is_expired) else False,
        )


def _manager_from_provider(provider: Any) -> Any:
    """Return a MemoryManager from a provider, a services object, or directly.

    A remote provider deliberately refuses service access, so every lookup is
    guarded and a missing manager becomes an honest unavailable state.
    """
    if provider is None:
        return None
    if callable(getattr(provider, "create_memory", None)) and callable(
        getattr(provider, "search", None)
    ):
        return provider
    try:
        services = services_from_provider(provider)
    except (AttributeError, RuntimeError):
        return None
    return getattr(services, "memory_manager", None)
