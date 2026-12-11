"""Deterministic mock state provider for the Phase 1 shell.

This provider exists to exercise the presentation layer honestly. It:

* reports every component as :attr:`StatusKind.MOCK`, never as connected;
* records submitted commands as *simulated* tasks, never as completed work;
* takes an injected clock so tests are deterministic;
* holds no model, task, or permission logic.

It is not a stub for Orion Core. When Core exists, it is replaced, not extended.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

from orion.config.settings import Severity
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

__all__ = ["MockStateProvider"]

MAX_RETAINED_EVENTS = 200


def _utc_now() -> datetime:
    return datetime.now(UTC)


class MockStateProvider:
    """In-memory, deterministic, explicitly simulated state."""

    def __init__(
        self,
        clock: Callable[[], datetime] | None = None,
        *,
        stream_delay_s: float = 0.0,
    ) -> None:
        if stream_delay_s < 0:
            raise ValueError("stream_delay_s must not be negative")
        self._clock = clock or _utc_now
        self._stream_delay_s = float(stream_delay_s)
        self._lock = threading.RLock()
        self._active_streams: dict[str, threading.Event] = {}
        self._events: list[EventRecord] = []
        self._tasks: list[TaskSummary] = []
        self._event_counter = 0
        self._task_counter = 0
        self._conversations: dict[str, dict[str, object]] = {}

        self._record(
            Severity.INFO,
            "workstation",
            "Orion Workstation started. No Core service, model, or task engine is connected.",
        )

    # -- StateProvider protocol ------------------------------------------

    @property
    def is_mock(self) -> bool:
        return True

    def autonomy_mode(self) -> str:
        """This provider has no permission gateway, so nothing is enforced."""
        return "simulated"

    def snapshot(self) -> AppSnapshot:
        with self._lock:
            tasks = tuple(self._tasks)
            events = tuple(self._events)
        return AppSnapshot(
            agent=ComponentStatus(
                component_id="agent",
                label="Resident Agent",
                kind=StatusKind.MOCK,
                detail="Simulated provider. No real agent or task engine is connected.",
            ),
            model=ComponentStatus(
                component_id="model",
                label="Model Runtime",
                kind=StatusKind.MOCK,
                detail="Simulated provider. Replies are labelled mock text; no model runs.",
            ),
            tasks=tasks,
            events=events,
            is_mock=True,
        )

    def submit_command(self, text: str, request_id: str) -> CommandResult:
        command = text.strip()
        if not command:
            return CommandResult(
                request_id=request_id,
                accepted=False,
                simulated=True,
                message="Command is empty.",
            )
        if len(command) > MAX_COMMAND_LENGTH:
            return CommandResult(
                request_id=request_id,
                accepted=False,
                simulated=True,
                message=f"Command exceeds {MAX_COMMAND_LENGTH} characters.",
            )

        with self._lock:
            self._task_counter += 1
            task = TaskSummary(
                task_id=f"sim-{self._task_counter:04d}",
                title=_summarise(command),
                state=TaskState.SIMULATED,
                note="Simulated locally. Nothing was executed.",
            )
            self._tasks.append(task)
            self._record(
                Severity.INFO,
                "composer",
                f"Simulated submission {task.task_id}: {_summarise(command)}",
            )

        return CommandResult(
            request_id=request_id,
            accepted=True,
            simulated=True,
            message=(
                f"Recorded simulated request {task.task_id}. "
                "No agent, model, or tool executed this command."
            ),
            task_id=task.task_id,
        )

    def cancel_task(self, task_id: str) -> TaskSummary:
        """Mark a simulated task cancelled without claiming real execution."""
        with self._lock:
            for index, task in enumerate(self._tasks):
                if task.task_id == task_id and task.state is TaskState.SIMULATED:
                    cancelled = TaskSummary(
                        task_id=task.task_id,
                        title=task.title,
                        state=TaskState.CANCELLED,
                        note="Simulated task cancelled. Nothing was executed.",
                        cancellation_status="confirmed",
                    )
                    self._tasks[index] = cancelled
                    return cancelled
        raise KeyError(f"task not found: {task_id}")

    def approve_task(self, task_id: str, plan_hash: str) -> TaskSummary:
        """Record a simulated approval; no capability is ever executed."""
        with self._lock:
            index, task = self._find_task(task_id)
            if task.state not in {TaskState.AWAITING_APPROVAL, TaskState.SIMULATED}:
                raise ValueError(f"task {task_id} is not awaiting approval")
            if task.plan_hash and plan_hash and task.plan_hash != plan_hash:
                raise ValueError("approved plan digest does not match the proposed plan")
            approved = replace(
                task,
                state=TaskState.SIMULATED,
                note="Approval recorded in simulation. Nothing was executed.",
                approval_status="approved",
            )
            self._tasks[index] = approved
            self._record(
                Severity.INFO, "tasks", f"Simulated approval {task_id}; nothing was executed."
            )
            return approved

    def reject_task(self, task_id: str) -> TaskSummary:
        """Record a simulated rejection; no capability is ever executed."""
        with self._lock:
            index, task = self._find_task(task_id)
            if task.state not in {TaskState.AWAITING_APPROVAL, TaskState.SIMULATED}:
                raise ValueError(f"task {task_id} is not awaiting approval")
            rejected = replace(
                task,
                state=TaskState.REJECTED,
                note="Rejected in simulation. Nothing was executed.",
                approval_status="rejected",
            )
            self._tasks[index] = rejected
            self._record(Severity.INFO, "tasks", f"Simulated rejection {task_id}.")
            return rejected

    def _find_task(self, task_id: str) -> tuple[int, TaskSummary]:
        for index, task in enumerate(self._tasks):
            if task.task_id == task_id:
                return index, task
        raise KeyError(f"task not found: {task_id}")

    def resident_ai_status(self) -> dict[str, object]:
        """A mock model is connected, and every reply is labelled simulated."""
        return {
            "connected": True,
            "mock": True,
            "state": "ready",
            "provider": "mock",
            "model": "mock-resident",
            "error": "",
        }

    def conversations(self) -> tuple[dict[str, object], ...]:
        from copy import deepcopy

        with self._lock:
            return tuple(deepcopy(record) for record in self._conversations.values())

    def create_conversation(self, title: str = "New conversation") -> dict[str, object]:
        now = self._clock().isoformat()
        record: dict[str, object] = {
            "conversation_id": uuid.uuid4().hex,
            "title": title[:120],
            "created_at": now,
            "updated_at": now,
            "messages": [],
        }
        with self._lock:
            self._conversations[str(record["conversation_id"])] = record
        return record

    def conversation(self, conversation_id: str) -> dict[str, object]:
        from copy import deepcopy

        with self._lock:
            try:
                return deepcopy(self._conversations[conversation_id])
            except KeyError as error:
                raise KeyError("conversation not found") from error

    def stream_conversation_message(
        self, conversation_id: str, text: str, on_delta: Callable[[str], None]
    ) -> dict[str, object]:
        """Produce a deterministic, clearly labelled simulated reply.

        The reply is chunked through ``on_delta`` exactly like a real stream, so
        the conversation UI (including stop) is fully exercised without a model.
        """
        user_text = text.strip()
        if not user_text or len(user_text) > 20_000:
            raise ValueError("message must contain 1–20000 characters")

        event = threading.Event()
        with self._lock:
            record = self._conversations.get(conversation_id)
            if record is None:
                raise KeyError("conversation not found")
            if conversation_id in self._active_streams:
                raise RuntimeError("a response is already being generated")
            self._active_streams[conversation_id] = event
            raw_messages = record.get("messages")
            if not isinstance(raw_messages, list):
                raw_messages = []
                record["messages"] = raw_messages
            messages: list[dict[str, object]] = raw_messages
            now = self._clock().isoformat()
            messages.append(
                {
                    "message_id": uuid.uuid4().hex,
                    "role": "user",
                    "content": user_text,
                    "created_at": now,
                    "status": "complete",
                }
            )
            assistant_id = uuid.uuid4().hex

        reply = (
            "[MOCK] Simulated reply from the mock resident AI. "
            f"No model was invoked. You said: {user_text[:200]}"
        )
        chunks = [reply[index : index + 16] for index in range(0, len(reply), 16)]
        collected: list[str] = []
        failed = False
        try:
            for chunk in chunks:
                if event.is_set():
                    break
                collected.append(chunk)
                on_delta(chunk)
                if self._stream_delay_s:
                    time.sleep(self._stream_delay_s)
        except Exception:
            failed = True
            raise
        finally:
            with self._lock:
                self._active_streams.pop(conversation_id, None)
                status = "failed" if failed else ("cancelled" if event.is_set() else "complete")
                messages.append(
                    {
                        "message_id": assistant_id,
                        "role": "assistant",
                        "content": "".join(collected),
                        "created_at": self._clock().isoformat(),
                        "status": status,
                    }
                )
                record["updated_at"] = self._clock().isoformat()
        return {
            "message_id": assistant_id,
            "conversation_id": conversation_id,
            "status": status,
        }

    def cancel_conversation(self, conversation_id: str) -> bool:
        """Signal an in-flight simulated reply to stop after its current chunk."""
        with self._lock:
            event = self._active_streams.get(conversation_id)
        if event is None:
            return False
        event.set()
        return True

    # -- internals --------------------------------------------------------

    def _record(self, severity: Severity, source: str, message: str) -> None:
        with self._lock:
            self._event_counter += 1
            self._events.append(
                EventRecord(
                    event_id=f"evt-{self._event_counter:05d}",
                    timestamp=self._clock(),
                    severity=severity,
                    source=source,
                    message=message,
                )
            )
            if len(self._events) > MAX_RETAINED_EVENTS:
                del self._events[: len(self._events) - MAX_RETAINED_EVENTS]


def _summarise(command: str, limit: int = 72) -> str:
    single_line = " ".join(command.split())
    if len(single_line) <= limit:
        return single_line
    return single_line[: limit - 1] + "…"
