"""Durable event archive, redaction, fail-closed writes, and Core wiring."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from orion.core import __main__ as core_main
from orion.core import tokens
from orion.core.event_archive import EventArchive, EventArchiveError
from orion.core.events import EventStream, OrionEvent
from orion.core.service import OrionCore
from orion.core.services import build_default_services

TIMESTAMP = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def _event(sequence: int, event_id: str, payload: dict[str, object] | None = None) -> OrionEvent:
    return OrionEvent(
        event_id=event_id,
        sequence=sequence,
        type="task.updated",
        payload={"task_id": f"t-{sequence}"} if payload is None else payload,
        timestamp=TIMESTAMP,
    )


@pytest.fixture()
def archive(tmp_path: Path) -> Iterator[EventArchive]:
    store = EventArchive(tmp_path / "events.db")
    yield store
    store.close()


def test_append_since_counts_and_wal(tmp_path: Path, archive: EventArchive) -> None:
    assert archive.journal_mode == "wal"
    for sequence in range(1, 4):
        archive.append(_event(sequence, f"evt-{sequence}"))

    assert archive.count() == 3
    assert archive.latest_sequence() == 3
    assert [event.sequence for event in archive.since(after=1, limit=2)] == [2, 3]
    assert archive.since(after=3, limit=10) == ()
    assert archive.db_path == tmp_path / "events.db"


def test_events_survive_reopen_and_sequence_continues(tmp_path: Path) -> None:
    path = tmp_path / "events.db"
    first = EventArchive(path)
    first.append(_event(1, "evt-1"))
    first.append(_event(2, "evt-2"))
    first.close()

    reopened = EventArchive(path)
    try:
        assert reopened.count() == 2
        assert reopened.latest_sequence() == 2
        assert [event.event_id for event in reopened.since(0, 10)] == ["evt-1", "evt-2"]
        assert reopened.since(0, 10)[0].timestamp == TIMESTAMP
    finally:
        reopened.close()


def test_unique_sequence_and_event_id_are_deduplicated(archive: EventArchive) -> None:
    event = _event(1, "evt-1")
    archive.append(event)
    archive.append(event)  # duplicate is a no-op
    assert archive.count() == 1

    with pytest.raises(EventArchiveError):
        archive.append(_event(1, "evt-2"))  # same sequence, different id
    with pytest.raises(EventArchiveError):
        archive.append(_event(2, "evt-1"))  # same id, different sequence
    assert archive.count() == 1


def test_since_is_bounded_and_rejects_invalid_cursors(archive: EventArchive) -> None:
    for sequence in range(1, 6):
        archive.append(_event(sequence, f"evt-{sequence}"))

    assert len(archive.since(after=0, limit=2)) == 2
    assert len(archive.since(after=0, limit=100)) == 5
    with pytest.raises(EventArchiveError):
        archive.since(after=-1)
    with pytest.raises(EventArchiveError):
        archive.since(after=0, limit=0)
    with pytest.raises(EventArchiveError):
        archive.since(after=0, limit=-3)


@pytest.mark.parametrize(
    "event",
    [
        None,
        _event(0, "evt-zero"),
        _event(1, " "),
        OrionEvent("evt", 1, "", {}, TIMESTAMP),
        OrionEvent("evt", 1, "type", None, TIMESTAMP),  # type: ignore[arg-type]
        OrionEvent("evt", 1, "type", {"bad": object()}, TIMESTAMP),
    ],
)
def test_invalid_events_fail_closed(archive: EventArchive, event: object) -> None:
    with pytest.raises(EventArchiveError):
        archive.append(event)  # type: ignore[arg-type]
    assert archive.count() == 0


def test_secret_and_prompt_fields_are_redacted(tmp_path: Path) -> None:
    path = tmp_path / "events.db"
    store = EventArchive(path)
    secret = "api-token-DO-NOT-STORE"
    store.append(
        _event(
            1,
            "evt-secret",
            {
                "task_id": "t-1",
                "request_id": "req-1",
                "access_token": secret,
                "prompt": f"use {secret} to login",
                "nested": [{"password": secret, "state": "running"}],
            },
        )
    )
    try:
        stored = path.read_bytes()
        assert secret.encode("utf-8") not in stored
        payload = store.since(0, 1)[0].payload
        assert payload["task_id"] == "t-1"
        assert payload["request_id"] == "req-1"
        assert payload["access_token"] == "[REDACTED]"
        assert payload["prompt"] == "[REDACTED]"
        assert payload["nested"] == [{"password": "[REDACTED]", "state": "running"}]
    finally:
        store.close()


def test_closed_archive_fails_closed(tmp_path: Path) -> None:
    store = EventArchive(tmp_path / "events.db")
    store.close()
    with pytest.raises(EventArchiveError):
        store.append(_event(1, "evt-1"))
    with pytest.raises(EventArchiveError):
        store.since(0, 1)


def test_event_stream_with_archive_preserves_publish_since_and_listeners(
    archive: EventArchive, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = EventStream(archive=archive)
    received: list[OrionEvent] = []
    unsubscribe = stream.subscribe(received.append)

    first = stream.publish("task.updated", {"task_id": "t-1"}, event_id="evt-1")
    duplicate = stream.publish("task.updated", {"task_id": "t-1"}, event_id="evt-1")
    second = stream.publish("task.finished", {"task_id": "t-2"}, event_id="evt-2")

    assert [event.sequence for event in (first, duplicate, second)] == [1, 1, 2]
    assert [event.event_id for event in received] == ["evt-1", "evt-2"]
    assert [event.sequence for event in stream.since(0).events] == [1, 2]
    assert archive.count() == 2
    assert [event.sequence for event in archive.since(0, 10)] == [1, 2]
    unsubscribe()

    def fail_archive(_event: OrionEvent) -> None:
        raise EventArchiveError("archive unavailable")

    monkeypatch.setattr(archive, "append", fail_archive)
    before = stream.sequence
    with pytest.raises(EventArchiveError):
        stream.publish("task.updated", {"task_id": "t-3"}, event_id="evt-3")
    assert stream.sequence == before
    assert len(received) == 2
    assert archive.count() == 2


def test_event_stream_continues_archived_sequence_after_restart(archive: EventArchive) -> None:
    archive.append(_event(1, "evt-old"))
    stream = EventStream(archive=archive)
    published = stream.publish("task.updated", {"task_id": "new"})

    assert published.sequence == 2
    assert stream.sequence == 2
    assert archive.latest_sequence() == 2
    # In-memory gap semantics are unchanged: the archive is not the resync buffer.
    assert [event.sequence for event in stream.since(0).events] == [2]


def test_orion_core_uses_an_injected_archive(tmp_path: Path, archive: EventArchive) -> None:
    core = OrionCore(
        token="archive-test-token",
        services=build_default_services(db_path=tmp_path / "orion.db"),
        event_archive=archive,
    )
    assert core.event_archive is archive
    core.start()
    try:
        published = core.publish("task.updated", {"task_id": "t-1"})
    finally:
        core.stop()

    events = archive.since(0, 10)
    assert [event.type for event in events] == ["core.started", "task.updated"]
    assert events[-1].event_id == published.event_id


def test_embedded_core_remains_in_memory(tmp_path: Path) -> None:
    core = OrionCore(
        token="no-archive-token",
        services=build_default_services(db_path=tmp_path / "orion.db"),
    )
    assert core.event_archive is None
    core.start()
    try:
        core.publish("task.updated", {"task_id": "t-1"})
    finally:
        core.stop()


def test_standalone_core_creates_archive_in_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core_main, "ensure_data_dir", lambda: tmp_path)
    monkeypatch.setattr(tokens, "_dpapi_support", lambda: (False, "test fallback"))
    stop_event = threading.Event()
    stop_event.set()

    assert core_main.main(["--port", "0"], stop_event=stop_event) == 0

    archive_path = tmp_path / "events.db"
    assert archive_path.exists()
    assert tokens.load_token(tmp_path / "core.token")
    reopened = EventArchive(archive_path)
    try:
        assert any(event.type == "core.started" for event in reopened.since(0, 10))
    finally:
        reopened.close()
