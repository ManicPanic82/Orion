"""Core-backed state provider for the Orion Workstation.

This provider reads state from Orion Core and submits commands through the
resident agent. It has two modes:

* **embedded** (default, backwards compatible): the provider owns an in-process
  :class:`~orion.core.service.OrionCore` facade. Used by existing tests and the
  default application start.
* **remote**: the provider holds a typed :class:`~orion.core.client.CoreApiClient`
  connected to a separately running ``orion-core`` process. The UI owns no task
  lifetime: stopping the provider only closes the client, never the Core.

In both modes the UI is a client. Events are notifications; the Core task ledger
is authoritative. After a disconnect the remote provider reloads the snapshot
and resumes events from its cursor, reporting gaps instead of inventing events.
"""

from __future__ import annotations

import secrets
import threading
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from orion.agent.planner import MockPlanner
from orion.config.settings import Severity
from orion.core.client import CoreApiClient, CoreApiError, CoreApiTransportError, Snapshot
from orion.core.events import OrionEvent
from orion.core.service import OrionCore
from orion.state.models import (
    MAX_COMMAND_LENGTH,
    AppSnapshot,
    CommandResult,
    ComponentStatus,
    EventRecord,
    StatusKind,
    TaskState,
    TaskSummary,
)
from orion.tasks.manager import TaskOperationError
from orion.tasks.models import Task, TaskStepState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from orion.core.client import TaskRecord as ApiTaskRecord

__all__ = ["CoreStateProvider"]

MAX_UI_EVENTS = 200
MAX_SEEN_EVENT_IDS = 1_000
EVENT_PAGE_SIZE = 50
MAX_RESYNC_PAGES = 5

_SAFE_EVENT_FIELDS = ("task_id", "objective_id", "state", "capability_id", "status")
_WARNING_TOKENS = ("failed", "error", "degraded", "warning", "paused", "cancelled", "denied")


def _model_status_kind(display_state: str, *, is_mock: bool) -> StatusKind:
    """Map an honest model display state onto a UI status kind."""
    if is_mock:
        return StatusKind.MOCK
    if display_state in {"ready", "busy"}:
        return StatusKind.OPERATIONAL
    if display_state == "unavailable":
        return StatusKind.UNAVAILABLE
    return StatusKind.DEGRADED


def _model_status_detail(display_state: str, *, is_mock: bool, last_error: str = "") -> str:
    label = {
        "ready": "Model ready",
        "busy": "Model busy (generating)",
        "loading": "Model loading",
        "recovering": "Model recovery in progress",
        "unavailable": "Model endpoint unavailable",
        "failed": "Model inference failed",
        "unloaded": "Model not loaded",
    }.get(display_state, display_state or "unknown")
    suffix = " (mock host, no real inference)" if is_mock else ""
    if last_error:
        suffix += f" — {last_error[:200]}"
    return label + suffix


def _map_task_state(state: Task) -> TaskState:
    try:
        return TaskState(state.state.value)
    except ValueError:
        return TaskState.SIMULATED


def _task_summary(task: Task) -> TaskSummary:
    total = len(task.steps)
    done = sum(1 for step in task.steps if step.state is TaskStepState.COMPLETED)
    notes: list[str] = []
    if total:
        notes.append(f"{done}/{total} steps done")
    if task.result_summary:
        notes.append(task.result_summary)
    if task.failure_code:
        notes.append(task.failure_code)
    failed_step = next((step for step in task.steps if step.error), None)
    if failed_step is not None:
        notes.append(failed_step.error or "")
    return TaskSummary(
        task_id=task.task_id,
        title=task.title or task.task_id[:8],
        state=_map_task_state(task),
        note="; ".join(notes),
        cancellation_status=task.cancellation_status.value,
        progress_completed=done,
        progress_total=total,
        failure_code=task.failure_code or "",
        recovery_safe=task.recovery_safe,
        request=task.request,
        plan_hash=task.plan_hash,
        approval_status=task.approval_status,
        steps=tuple(step.as_dict() for step in task.steps),
    )


def _api_task_summary(task: ApiTaskRecord) -> TaskSummary:
    done, total = task.progress
    notes: list[str] = []
    if total:
        notes.append(f"{done}/{total} steps done")
    if task.result_summary:
        notes.append(task.result_summary)
    if task.failure_code:
        notes.append(task.failure_code)
    failed_step = next((step for step in task.steps if step.error), None)
    if failed_step is not None:
        notes.append(failed_step.error or "")
    return TaskSummary(
        task_id=task.task_id,
        title=task.title or task.task_id[:8],
        state=_map_state_value(task.state),
        note="; ".join(notes),
        cancellation_status=task.cancellation_status,
        progress_completed=done,
        progress_total=total,
        failure_code=task.failure_code or "",
        recovery_safe=task.recovery_safe,
        request=task.request,
        plan_hash=task.plan_hash,
        approval_status=task.approval_status,
        steps=tuple(
            {
                "step_id": step.step_id,
                "capability_id": step.capability_id,
                "input": step.input,
                "review_preview": step.review_preview,
                "output": step.output,
                "expected_outcome": step.expected_outcome,
                "dependencies": step.dependencies,
                "risk": step.risk,
                "approval_required": step.approval_required,
            }
            for step in task.steps
        ),
    )


def _map_state_value(value: str) -> TaskState:
    try:
        return TaskState(value)
    except ValueError:
        return TaskState.SIMULATED


def _event_severity(event: OrionEvent) -> Severity:
    declared = event.payload.get("severity")
    if isinstance(declared, str):
        try:
            return Severity(declared.upper())
        except ValueError:
            pass
    lowered = event.type.lower()
    if any(token in lowered for token in _WARNING_TOKENS):
        suffix = lowered.rsplit(".", 1)[-1]
        return Severity.ERROR if suffix in {"failed", "error", "denied"} else Severity.WARNING
    return Severity.INFO


def _event_message(event: OrionEvent) -> str:
    """Describe a real event without echoing raw prompts or payloads."""
    parts = [f"{event.type} (#{event.sequence})"]
    for key in _SAFE_EVENT_FIELDS:
        value = event.payload.get(key)
        if isinstance(value, (str, int)) and len(str(value)) <= 64:
            parts.append(f"{key}={value}")
    return " ".join(parts)


class CoreStateProvider:
    """Implements :class:`StateProvider` against an embedded or remote Core."""

    def __init__(
        self,
        core: OrionCore | None = None,
        *,
        token: str = "",
        client: CoreApiClient | None = None,
        unsloth_model: str | None = None,
        unsloth_executable: str | None = None,
        unsloth_output_root: str | None = None,
    ) -> None:
        if core is not None and client is not None:
            raise ValueError("pass either an embedded Core or a remote client, not both")
        self._mode = "remote" if client is not None else "embedded"
        self._client = client
        self._core: OrionCore | None = None
        if self._mode == "embedded":
            # An embedded Core still serves a loopback API; give it an ephemeral
            # token rather than leaving that listener unauthenticated.
            self._core = core or OrionCore(
                token=token or secrets.token_urlsafe(32),
                unsloth_model=unsloth_model,
                unsloth_executable=unsloth_executable,
                unsloth_output_root=unsloth_output_root,
            )
        self._events: list[EventRecord] = []
        self._events_lock = threading.RLock()
        self._seen_event_ids: deque[str] = deque(maxlen=MAX_SEEN_EVENT_IDS)
        self._seen_event_set: set[str] = set()
        self._event_cursor = 0
        self._started = False
        self._connected = False
        self._remote_mock: bool | None = None
        self._remote_autonomy = ""
        self._remote_policy_display = ""
        self._remote_gateway = None
        self._remote_stream_lock = threading.Lock()
        self._remote_streams: list[tuple[threading.Event, threading.Thread]] = []

    # -- StateProvider protocol -------------------------------------------

    @property
    def core(self) -> OrionCore:
        """The embedded Core facade (remote mode never exposes one)."""
        if self._core is None:
            raise RuntimeError("remote provider does not own an embedded Core")
        return self._core

    @property
    def services(self):  # noqa: ANN201 - services.CoreServices
        """The composed Core services (embedded mode only)."""
        if self._core is None:
            raise RuntimeError("remote provider cannot access Core services directly")
        return self._core.services

    @property
    def mode(self) -> str:
        """``embedded`` or ``remote``."""
        return self._mode

    @property
    def permission_gateway(self):
        """The real gateway (embedded) or an API-backed adapter (remote)."""
        if self._mode == "remote":
            if self._remote_gateway is None:
                from orion.ui.remote_permission_gateway import RemotePermissionGateway

                assert self._client is not None
                self._remote_gateway = RemotePermissionGateway(self._client)
            return self._remote_gateway
        assert self._core is not None
        return self._core.services.permission_gateway

    def autonomy_mode(self) -> str:
        """The permission-gateway autonomy mode this provider is bound to.

        Embedded mode reads the real gateway directly; remote mode returns the
        value carried by the last authoritative Core snapshot (empty until the
        first successful connection).
        """
        if self._mode == "remote":
            return self._remote_autonomy
        assert self._core is not None
        gateway = getattr(self._core.services, "permission_gateway", None)
        mode = getattr(gateway, "mode", "")
        return str(getattr(mode, "value", mode) or "")

    def autonomy_policy_display(self) -> str:
        """Human-readable autonomy policy, when one is configured."""
        if self._mode == "remote":
            return self._remote_policy_display
        assert self._core is not None
        policy = getattr(self._core.services.permission_gateway, "autonomy_policy", None)
        if policy is None:
            return ""
        from orion.autonomy import policy_display

        return policy_display(policy)

    def subscribe_events(self, listener: Callable[[EventRecord], None]) -> Callable[[], None]:
        """Register a live push listener for Core events.

        Embedded mode forwards in-process Core events. Remote mode consumes the
        loopback SSE stream and reconnects from its cursor with bounded backoff;
        the listener runs on a background thread, so a UI caller must marshal to
        its own thread. Backfills retained events first so a late subscriber
        does not miss startup notifications. Events are notifications only:
        the snapshot stays authoritative, and a gap asks the caller to resync.
        """
        if self._mode == "remote":
            return self._subscribe_remote_events(listener)
        if self._core is None:
            raise RuntimeError("live push events require a Core")
        stream = self._core.event_stream()

        def _forward(event: OrionEvent) -> None:
            with self._events_lock:
                record = self._record_event_locked(event)
            if record is not None:
                listener(record)

        # Subscribe before backfilling so no event published in between is lost.
        # Both paths dedupe under the same lock, so each event notifies once.
        unsubscribe = stream.subscribe(_forward)
        with self._events_lock:
            page = stream.since(0, limit=MAX_UI_EVENTS)
            backfilled = [
                record
                for event in page.events
                if (record := self._record_event_locked(event)) is not None
            ]
        for record in backfilled:
            listener(record)
        return unsubscribe

    def _subscribe_remote_events(
        self, listener: Callable[[EventRecord], None]
    ) -> Callable[[], None]:
        """Consume the Core SSE stream on a daemon thread with backoff."""
        client = self._client
        if client is None:
            raise RuntimeError("live push events require a remote client")
        stream_events = getattr(client, "stream_events", None)
        if not callable(stream_events):
            raise RuntimeError("remote client does not support a live event stream")
        stop_event = threading.Event()

        def _on_event(event: OrionEvent) -> None:
            with self._events_lock:
                record = self._record_event_locked(event)
                self._event_cursor = max(self._event_cursor, event.sequence)
            if record is not None:
                listener(record)

        def _on_gap(latest_sequence: int) -> None:
            with self._events_lock:
                self._event_cursor = max(self._event_cursor, latest_sequence)
            record = self._publish_event(
                Severity.WARNING,
                "ui",
                "Event history gap detected; authoritative state reloaded.",
            )
            listener(record)

        def _run() -> None:
            delay = 0.5
            warned = False
            while not stop_event.is_set():
                try:
                    stream_events(
                        after=self._event_cursor,
                        on_event=_on_event,
                        on_gap=_on_gap,
                        stop_event=stop_event,
                    )
                except CoreApiError as error:
                    if stop_event.is_set():
                        return
                    if not warned:
                        warned = True
                        record = self._publish_event(
                            Severity.WARNING,
                            "ui",
                            f"Live event stream unavailable ({error.code}); retrying with resync.",
                        )
                        listener(record)
                    if stop_event.wait(delay):
                        return
                    delay = min(delay * 2, 10.0)
                except Exception as error:  # noqa: BLE001 - keep the UI notified
                    if stop_event.is_set():
                        return
                    if not warned:
                        warned = True
                        record = self._publish_event(
                            Severity.WARNING,
                            "ui",
                            f"Live event stream failed ({type(error).__name__}); "
                            "retrying with resync.",
                        )
                        listener(record)
                    if stop_event.wait(delay):
                        return
                    delay = min(delay * 2, 10.0)
                else:
                    if stop_event.is_set():
                        return
                    # A clean end without a stop request is unexpected; reconnect
                    # from the cursor rather than silently dropping notifications.
                    delay = 0.5
                    if stop_event.wait(0.5):
                        return

        thread = threading.Thread(target=_run, name="orion-ui-event-stream", daemon=True)
        with self._remote_stream_lock:
            self._remote_streams.append((stop_event, thread))
        thread.start()

        def _unsubscribe() -> None:
            stop_event.set()
            close_stream = getattr(client, "close_stream", None)
            if callable(close_stream):
                close_stream()
            with self._remote_stream_lock:
                self._remote_streams = [
                    entry for entry in self._remote_streams if entry[0] is not stop_event
                ]
            thread.join(timeout=2.0)

        return _unsubscribe

    @property
    def client(self) -> CoreApiClient | None:
        """The remote API client, if this provider is in remote mode."""
        return self._client

    @property
    def is_mock(self) -> bool:
        """True while planning or inference is deterministic/mock.

        The Core wiring and permission gateway are real, but a mock planner or
        mock model host means the assistant is not yet model-driven. Presenting
        that as an operational resident AI would violate the mock discipline
        contract.
        """
        if self._mode == "remote":
            if self._remote_mock is None:
                self._remote_mock = self._load_mock_flag()
            return self._remote_mock
        assert self._core is not None
        planner = getattr(self._core.services.agent, "planner", None)
        if isinstance(planner, MockPlanner):
            return True
        return bool(getattr(self._core.services.model_manager, "is_mock", False))

    def snapshot(self) -> AppSnapshot:
        if self._mode == "remote":
            return self._remote_snapshot()
        assert self._core is not None
        services = self._core.services
        model_status = services.model_manager.status
        display_state = model_status.display_state or model_status.state.value
        tasks = tuple(_task_summary(t) for t in services.task_manager.list_snapshot_tasks())
        mock = self.is_mock
        planner = getattr(services.agent, "planner", None)
        model_driven = not mock and getattr(planner, "is_model_driven", False)
        agent_detail = "Wired to tasks and the permission gateway. " + (
            "Planning is deterministic rule-based; no model inference participates."
            if not model_driven
            else "Model-driven planning is active."
        )
        return AppSnapshot(
            agent=ComponentStatus(
                component_id="agent",
                label="Resident Agent",
                kind=StatusKind.MOCK if mock else StatusKind.OPERATIONAL,
                detail=agent_detail,
            ),
            model=ComponentStatus(
                component_id="model",
                label="Model Runtime",
                kind=_model_status_kind(display_state, is_mock=services.model_manager.is_mock),
                detail=_model_status_detail(
                    display_state,
                    is_mock=services.model_manager.is_mock,
                    last_error=model_status.last_error or "",
                ),
            ),
            tasks=tasks,
            events=self._event_snapshot(),
            is_mock=mock,
        )

    def submit_command(self, text: str, request_id: str) -> CommandResult:
        command = text.strip()
        if not command:
            return CommandResult(
                request_id=request_id,
                accepted=False,
                simulated=False,
                message="Command is empty.",
            )
        if len(command) > MAX_COMMAND_LENGTH:
            return CommandResult(
                request_id=request_id,
                accepted=False,
                simulated=False,
                message=f"Command exceeds {MAX_COMMAND_LENGTH} characters.",
            )
        if self._mode == "remote":
            return self._remote_submit(command, request_id)
        assert self._core is not None
        simulated = self.is_mock
        task = self._core.accept_objective(command, request_id=request_id)
        try:
            self._core.start_task(task.task_id)
        except TaskOperationError:
            # An idempotent repeated objective may already be running or terminal.
            task = self._core.services.task_manager.get_task(task.task_id)
        return CommandResult(
            request_id=request_id,
            accepted=True,
            simulated=simulated,
            message=(
                f"Accepted. Objective {task.objective_id} -> task {task.task_id} "
                f"(state: {task.state.value}). Plan generation is queued for review."
            ),
            task_id=task.task_id,
        )

    def cancel_task(self, task_id: str):
        """Request task cancellation in either Core ownership mode."""
        if self._mode == "remote":
            assert self._client is not None
            return self._client.cancel_task(task_id, request_id=uuid.uuid4().hex)
        assert self._core is not None
        return self._core.cancel_task(task_id)

    def approve_task(self, task_id: str, plan_hash: str):
        if self._mode == "remote":
            assert self._client is not None
            return self._client.approve_task(task_id, plan_hash)
        assert self._core is not None
        return self._core.approve_task(task_id, plan_hash)

    def reject_task(self, task_id: str):
        if self._mode == "remote":
            assert self._client is not None
            return self._client.reject_task(task_id)
        assert self._core is not None
        return self._core.reject_task(task_id)

    def resident_ai_status(self) -> dict[str, object]:
        if self._mode == "remote":
            assert self._client is not None
            return self._client.resident_ai_status()
        assert self._core is not None
        return self._core.resident_ai_status()

    def conversations(self) -> list | tuple:
        if self._mode == "remote":
            assert self._client is not None
            return self._client.conversations()
        assert self._core is not None
        return self._core.services.conversation_manager.list()

    def create_conversation(self, title: str = "New conversation") -> object:
        if self._mode == "remote":
            assert self._client is not None
            return self._client.create_conversation(title)
        assert self._core is not None
        return self._core.services.conversation_manager.create(title)

    def conversation(self, conversation_id: str) -> dict[str, object]:
        if self._mode == "remote":
            assert self._client is not None
            return self._client.conversation(conversation_id)
        assert self._core is not None
        item, messages = self._core.services.conversation_manager.get(conversation_id)
        return {"conversation": item, "messages": messages}

    def stream_conversation_message(
        self, conversation_id: str, text: str, on_delta: Callable[[str], None]
    ) -> dict[str, object]:
        if self._mode == "remote":
            assert self._client is not None
            return self._client.stream_conversation_message(
                conversation_id, text, on_delta=on_delta
            )
        assert self._core is not None
        message = self._core.services.conversation_manager.respond(
            conversation_id, text, on_delta=on_delta
        )
        return {"message_id": message.message_id, "status": message.status}

    def cancel_conversation(self, conversation_id: str) -> bool:
        if self._mode == "remote":
            assert self._client is not None
            return self._client.cancel_conversation(conversation_id)
        assert self._core is not None
        return self._core.cancel_conversation(conversation_id)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Connect to Core (remote) or start the embedded Core (idempotent)."""
        if self._started:
            return
        if self._mode == "remote":
            assert self._client is not None
            snapshot = self._client.snapshot()
            self._remote_mock = snapshot.agent_mock or snapshot.model_mock
            self._remote_autonomy = snapshot.autonomy
            self._remote_policy_display = snapshot.autonomy_policy
            self._event_cursor = snapshot.event_cursor
            self._connected = True
            self._started = True
            self._publish_event(
                Severity.INFO,
                "ui",
                f"Connected to Orion Core {snapshot.version} in remote mode.",
            )
            return
        assert self._core is not None
        self._core.start()
        self._started = True
        self._publish_event(
            Severity.INFO, "core", f"Orion Core {self._core.status.version} started (resident)."
        )

    def stop(self) -> None:
        """Disconnect the UI client; never stop a separately running Core."""
        if not self._started:
            return
        self._started = False
        if self._mode == "remote":
            self._connected = False
            assert self._client is not None
            with self._remote_stream_lock:
                streams = list(self._remote_streams)
                self._remote_streams.clear()
            for stop_event, _thread in streams:
                stop_event.set()
            # Closing the client also unblocks an in-flight stream read.
            self._client.close()
            self._publish_event(
                Severity.INFO, "ui", "Disconnected from Orion Core; Core continues independently."
            )
            return
        assert self._core is not None
        self._core.stop()

    # -- remote mode internals --------------------------------------------

    def _load_mock_flag(self) -> bool:
        assert self._client is not None
        snapshot = self._client.snapshot()
        self._event_cursor = snapshot.event_cursor
        self._remote_autonomy = snapshot.autonomy
        return snapshot.agent_mock or snapshot.model_mock

    def _remote_snapshot(self) -> AppSnapshot:
        assert self._client is not None
        try:
            snapshot = self._client.snapshot()
        except CoreApiError as error:
            if self._connected:
                self._publish_event(
                    Severity.WARNING,
                    "ui",
                    f"Core connection lost ({error.code}); authoritative state not refreshed.",
                )
            self._connected = False
            raise
        self._remote_mock = snapshot.agent_mock or snapshot.model_mock
        self._remote_autonomy = snapshot.autonomy
        if not self._connected:
            self._connected = True
            # A snapshot is authoritative at its cursor, so gaps during the
            # outage do not need to be replayed as invented events.
            self._event_cursor = snapshot.event_cursor
            self._publish_event(
                Severity.INFO, "ui", "Reconnected to Orion Core; authoritative state reloaded."
            )
        else:
            try:
                self._drain_events(snapshot.event_cursor)
            except CoreApiError as error:
                self._connected = False
                self._publish_event(
                    Severity.WARNING,
                    "ui",
                    f"Event stream unavailable ({error.code}); snapshot remains authoritative.",
                )
        return self._render_snapshot(snapshot)

    def _drain_events(self, target: int) -> None:
        """Fetch real events up to ``target`` with bounded pagination."""
        assert self._client is not None
        for _ in range(MAX_RESYNC_PAGES):
            page = self._client.events(after=self._event_cursor, limit=EVENT_PAGE_SIZE)
            for event in page.events:
                self._append_remote_event(event)
            if page.gap:
                self._publish_event(
                    Severity.WARNING,
                    "ui",
                    "Event history gap detected; authoritative state reloaded.",
                )
                self._event_cursor = max(self._event_cursor, page.latest_sequence)
                return
            if not page.events or page.next_cursor <= self._event_cursor:
                return
            self._event_cursor = page.next_cursor
            if self._event_cursor >= target:
                return

    def _render_snapshot(self, snapshot: Snapshot) -> AppSnapshot:
        mock = snapshot.agent_mock or snapshot.model_mock
        display_state = snapshot.model_display_state or snapshot.model_state
        return AppSnapshot(
            agent=ComponentStatus(
                component_id="agent",
                label="Resident Agent",
                kind=StatusKind.MOCK if mock else StatusKind.OPERATIONAL,
                detail=snapshot.agent_detail,
            ),
            model=ComponentStatus(
                component_id="model",
                label="Model Runtime",
                kind=_model_status_kind(display_state, is_mock=snapshot.model_mock),
                detail=_model_status_detail(display_state, is_mock=snapshot.model_mock),
            ),
            tasks=tuple(_api_task_summary(task) for task in snapshot.tasks),
            events=self._event_snapshot(),
            is_mock=mock,
        )

    def _remote_submit(self, command: str, request_id: str) -> CommandResult:
        assert self._client is not None
        try:
            simulated = self.is_mock
            task = self._client.submit_objective(command, request_id=request_id)
        except CoreApiError as error:
            if isinstance(error, CoreApiTransportError):
                self._connected = False
            self._publish_event(Severity.WARNING, "ui", f"Core rejected command ({error.code}).")
            return CommandResult(
                request_id=request_id,
                accepted=False,
                simulated=False,
                message=f"Core rejected the command ({error.code}).",
            )
        self._connected = True
        return CommandResult(
            request_id=request_id,
            accepted=True,
            simulated=simulated,
            message=(
                f"Accepted. Objective {task.objective_id} -> task {task.task_id} "
                f"(state: {task.state}). Plan generation is queued for review."
            ),
            task_id=task.task_id,
        )

    def _record_event_locked(self, event: OrionEvent) -> EventRecord | None:
        if event.event_id in self._seen_event_set:
            return None
        self._seen_event_set.add(event.event_id)
        self._seen_event_ids.append(event.event_id)
        if len(self._seen_event_set) > MAX_SEEN_EVENT_IDS:
            expired = len(self._seen_event_set) - MAX_SEEN_EVENT_IDS
            for old_id in list(self._seen_event_ids)[:expired]:
                self._seen_event_set.discard(old_id)
        record = EventRecord(
            event_id=event.event_id,
            timestamp=event.timestamp,
            severity=_event_severity(event),
            source=event.type.split(".", 1)[0] or "core",
            message=_event_message(event),
        )
        self._events.append(record)
        if len(self._events) > MAX_UI_EVENTS:
            del self._events[: len(self._events) - MAX_UI_EVENTS]
        return record

    def _append_remote_event(self, event: OrionEvent) -> None:
        with self._events_lock:
            self._record_event_locked(event)

    # -- local client-side events -----------------------------------------

    def _event_snapshot(self) -> tuple[EventRecord, ...]:
        with self._events_lock:
            return tuple(self._events)

    def _publish_event(self, severity: Severity, source: str, message: str) -> EventRecord:
        with self._events_lock:
            record = EventRecord(
                event_id=str(uuid.uuid4()),
                timestamp=datetime.now(UTC),
                severity=severity,
                source=source,
                message=message,
            )
            self._events.append(record)
            if len(self._events) > MAX_UI_EVENTS:
                del self._events[: len(self._events) - MAX_UI_EVENTS]
            return record
