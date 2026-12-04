"""Live SSE event stream: server, client and remote provider push."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from orion.core.api import EVENTS_STREAM_PATH, HOST
from orion.core.client import CoreApiClient, CoreApiTransportError
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.ui.core_state_provider import CoreStateProvider

TOKEN = "stream-test-token"


@pytest.fixture()
def make_core(tmp_path: Path) -> Callable[[], OrionCore]:
    created: list[OrionCore] = []

    def _make() -> OrionCore:
        core = OrionCore(
            token=TOKEN,
            host=HOST,
            port=0,
            services=build_default_services(db_path=tmp_path / "orion.db"),
        )
        core.start()
        created.append(core)
        return core

    yield _make
    for core in created:
        core.stop()


def _client(core: OrionCore) -> CoreApiClient:
    return CoreApiClient(f"http://{HOST}:{core.api.port}", token=TOKEN)


def _wait_for(predicate: Callable[[], bool], *, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# -- server ---------------------------------------------------------------


def test_stream_requires_auth(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    request = Request(f"http://{HOST}:{core.api.port}{EVENTS_STREAM_PATH}", method="GET")
    with pytest.raises(HTTPError) as raised:
        urlopen(request, timeout=5.0)
    assert raised.value.code == 401


def test_server_stop_terminates_an_open_stream(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    client = _client(core)
    received = threading.Event()
    finished = threading.Event()

    def consume() -> None:
        try:
            client.stream_events(after=0, on_event=lambda _event: received.set())
        except Exception:  # noqa: BLE001 - a stop may surface as a transport error
            pass
        finally:
            finished.set()

    thread = threading.Thread(target=consume, daemon=True)
    thread.start()
    core.publish("ui.probe", {})
    assert received.wait(timeout=5.0) is True
    core.stop()
    assert finished.wait(timeout=5.0) is True
    assert thread.is_alive() is False


# -- client ---------------------------------------------------------------


def test_stream_delivers_published_events_and_stops(
    make_core: Callable[[], OrionCore],
) -> None:
    core = make_core()
    client = _client(core)
    events: list[str] = []
    stop_event = threading.Event()

    def consume() -> None:
        client.stream_events(
            after=0,
            on_event=lambda event: events.append(event.type),
            stop_event=stop_event,
        )

    thread = threading.Thread(target=consume, daemon=True)
    thread.start()
    core.publish("task.queued", {"task_id": "stream-task-1"})

    assert _wait_for(lambda: "task.queued" in events)
    stop_event.set()
    client.close_stream()
    thread.join(timeout=5.0)
    assert thread.is_alive() is False


def test_stream_gap_notification_updates_the_cursor(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    client = _client(core)
    gaps: list[int] = []
    client._dispatch_sse("gap", '{"latest_sequence": 42}', lambda _event: None, gaps.append)
    assert gaps == [42]


# -- remote provider ------------------------------------------------------


def test_remote_provider_reports_stream_failure_and_retries() -> None:
    class FlakyClient:
        def __init__(self) -> None:
            self.calls = 0
            self.retried = threading.Event()

        def stream_events(self, *, after, on_event, on_gap, stop_event):  # noqa: ANN001
            self.calls += 1
            if self.calls == 1:
                raise CoreApiTransportError("dial failed")
            self.retried.set()
            stop_event.wait(5.0)

    client = FlakyClient()
    provider = CoreStateProvider(client=client)  # type: ignore[arg-type]
    records: list[str] = []
    unsubscribe = provider.subscribe_events(lambda record: records.append(record.message))
    try:
        assert client.retried.wait(timeout=5.0) is True
        assert any("Live event stream unavailable" in message for message in records)
        assert client.calls >= 2
    finally:
        unsubscribe()
    assert provider._remote_streams == []


def test_remote_provider_pushes_events_without_polling(
    make_core: Callable[[], OrionCore],
) -> None:
    core = make_core()
    provider = CoreStateProvider(client=_client(core))
    provider.start()
    records: list[str] = []
    unsubscribe = provider.subscribe_events(lambda record: records.append(record.message))
    try:
        core.publish("task.approved", {"task_id": "remote-task-1", "state": "approved"})
        assert _wait_for(lambda: any("task.approved" in message for message in records))
    finally:
        unsubscribe()
        provider.stop()
    assert provider.mode == "remote"
