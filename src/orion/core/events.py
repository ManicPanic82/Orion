"""Orion Core event stream.

Events carry a stable ``event_id`` and a monotonic ``sequence``. Delivery is
treated as at-least-once: consumers tolerate duplicates, and republishing the
same ``event_id`` is a no-op for listeners.

A bounded in-memory history supports reconnect/resync. It is a notification
buffer only -- task, approval and profile state stay in the authoritative
stores. When a consumer's cursor falls behind the retained window,
:meth:`EventStream.since` reports ``gap=True`` so the consumer reloads the
authoritative snapshot instead of pretending the missing events never existed.

An optional durable :mod:`orion.core.event_archive` may be injected for export
and restart survival. It does not replace the authoritative stores or change
``since``/gap behaviour.
"""

from __future__ import annotations

import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import only used for type checking
    from orion.core.event_archive import EventArchive

__all__ = ["MAX_EVENT_HISTORY", "EventPage", "EventStream", "OrionEvent"]

MAX_EVENT_HISTORY = 1_000


@dataclass(frozen=True, slots=True)
class OrionEvent:
    """A single Orion Core event."""

    event_id: str
    sequence: int
    type: str
    payload: dict[str, object]
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class EventPage:
    """A resync page returned by :meth:`EventStream.since`.

    ``next_cursor`` is the last sequence included in ``events`` (or ``after``
    when the page is empty). ``gap`` is true when the requested cursor is older
    than the oldest retained event, meaning notifications were lost and the
    caller must reload authoritative state.
    """

    events: tuple[OrionEvent, ...]
    next_cursor: int
    latest_sequence: int
    gap: bool = False


EventListener = Callable[[OrionEvent], None]


class EventStream:
    """Sequence-assigned, duplicate-tolerant event stream with a resync buffer."""

    def __init__(
        self,
        *,
        history_limit: int = MAX_EVENT_HISTORY,
        archive: EventArchive | None = None,
    ) -> None:
        if history_limit < 1:
            raise ValueError("history_limit must be positive")
        self._archive = archive
        # Continue an archived sequence across a Core restart so sequence
        # assignment stays unique. In-memory since()/gap semantics are unchanged:
        # the archive is a notification/export record, not a resync buffer.
        self._sequence = archive.latest_sequence() if archive is not None else 0
        self._seen: set[str] = set()
        self._listeners: list[EventListener] = []
        self._history: deque[OrionEvent] = deque(maxlen=history_limit)
        self._lock = threading.RLock()

    @property
    def sequence(self) -> int:
        """The sequence assigned to the most recently accepted event."""
        with self._lock:
            return self._sequence

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        """Register a listener and return an unsubscribe callable."""
        with self._lock:
            self._listeners.append(listener)

        def _unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return _unsubscribe

    def publish(
        self, event_type: str, payload: dict[str, object], *, event_id: str | None = None
    ) -> OrionEvent:
        """Publish an event, assigning a sequence; duplicates are ignored."""
        resolved_id = event_id or str(uuid.uuid4())
        with self._lock:
            if resolved_id in self._seen:
                # At-least-once delivery: an already-seen event is not re-emitted.
                return OrionEvent(
                    event_id=resolved_id,
                    sequence=self._sequence,
                    type=event_type,
                    payload=dict(payload),
                    timestamp=datetime.now(),
                )

            event = OrionEvent(
                event_id=resolved_id,
                sequence=self._sequence + 1,
                type=event_type,
                payload=dict(payload),
                timestamp=datetime.now(),
            )
            # Archive under the same lock, before mutating in-memory state. If
            # the configured archive fails, publish raises and no listener sees
            # an event that was never recorded.
            if self._archive is not None:
                self._archive.append(event)
            self._sequence = event.sequence
            # The dedup set must not grow without bound: an id only matters
            # while its event is still inside the resync window. Once the
            # oldest event is evicted from history, a replay of it is already
            # reported as a gap, so its id can be forgotten too.
            if self._history.maxlen is not None and len(self._history) >= self._history.maxlen:
                self._seen.discard(self._history[0].event_id)
            self._seen.add(resolved_id)
            self._history.append(event)
            listeners = list(self._listeners)

        # Listeners run outside the lock so a listener may safely publish.
        for listener in listeners:
            listener(event)
        return event

    def since(self, after: int, limit: int = 100) -> EventPage:
        """Return retained events with ``sequence > after``, oldest first.

        ``after`` is a cursor, not a count. A negative cursor or non-positive
        limit is rejected rather than silently broadened.
        """
        if after < 0:
            raise ValueError("after must be non-negative")
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._lock:
            latest = self._sequence
            selected = tuple(event for event in self._history if event.sequence > after)[:limit]
            oldest = self._history[0].sequence if self._history else latest + 1
            gap = bool(self._history) and after < oldest - 1
            next_cursor = selected[-1].sequence if selected else after
            return EventPage(
                events=selected,
                next_cursor=next_cursor,
                latest_sequence=latest,
                gap=gap,
            )
