"""Typed loopback API client for Orion Core.

The Workstation uses this client to operate as a *client* of a separately
running Orion Core. It enforces loopback-only URLs, sends a bearer token on
every request, carries correlation and idempotency identifiers, and converts
responses into validated dataclasses. Events are consumed as notifications:
after a disconnect the caller reloads :meth:`CoreApiClient.snapshot` and treats
that authoritative ledger as the truth.

No persistent socket is kept between calls (``urllib`` opens and closes one per
request), so :meth:`CoreApiClient.close` only invalidates the client. The Core
API server owns and closes its listening socket in ``OrionApiServer.stop()``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from orion.core.api import (
    DEFAULT_EVENT_PAGE,
    DELEGATION_STATE_PATH,
    DELEGATION_TASKS_PATH,
    EVENTS_PATH,
    EVENTS_STREAM_PATH,
    GAMING_EPISODES_PATH,
    GAMING_STATE_PATH,
    HEALTH_PATH,
    LEARNING_DATASETS_PATH,
    LEARNING_EVALUATIONS_PATH,
    LEARNING_EXPERIENCES_PATH,
    LEARNING_PROMOTIONS_PATH,
    LEARNING_RUNS_PATH,
    LEARNING_STATE_PATH,
    LOOPBACK_HOSTS,
    MAX_EVENT_PAGE,
    MAX_ID_LENGTH,
    MAX_OBJECTIVE_LENGTH,
    OBJECTIVES_PATH,
    PERMISSIONS_APPROVALS_PATH,
    PERMISSIONS_AUDIT_PATH,
    PERMISSIONS_GRANTS_PATH,
    PERMISSIONS_POLICY_PATH,
    PERMISSIONS_STATE_PATH,
    SCHEMA_VERSION,
    SNAPSHOT_PATH,
    VOICE_PTT_START_PATH,
    VOICE_PTT_STOP_PATH,
    VOICE_STATE_PATH,
    VOICE_STOP_SPEAKING_PATH,
    VOICE_SUBMIT_TRANSCRIPTION_PATH,
)
from orion.core.events import EventPage, OrionEvent

__all__ = [
    "ApiEvent",
    "CoreApiAuthError",
    "CoreApiClient",
    "CoreApiConflictError",
    "CoreApiConfigError",
    "CoreApiError",
    "CoreApiProtocolError",
    "CoreApiTransportError",
    "CoreApiUnavailableError",
    "CoreApiValidationError",
    "ConversationRecord",
    "HealthCheckRecord",
    "HealthStatus",
    "Snapshot",
    "TaskRecord",
    "TaskStepRecord",
]


DEFAULT_TIMEOUT = 5.0
MAX_ATTEMPTS = 3
# A stream read blocks between notifications; the server heartbeats every few
# seconds, so this also detects a dead peer.
STREAM_READ_TIMEOUT = 30.0


class CoreApiError(Exception):
    """Base typed error for the Core API client."""

    def __init__(self, code: str, message: str | None = None, *, status: int | None = None) -> None:
        resolved = message or code
        super().__init__(resolved)
        self.code = code
        self.message = resolved
        self.status = status


class CoreApiConfigError(CoreApiError, ValueError):
    """The client was configured with an unsafe or incomplete endpoint."""


class CoreApiTransportError(CoreApiError):
    """The Core could not be reached, or the client was closed."""


class CoreApiProtocolError(CoreApiError):
    """The Core returned a response that does not match the API contract."""


class CoreApiAuthError(CoreApiError):
    """The bearer token was missing, invalid, or not authorised."""


class CoreApiValidationError(CoreApiError):
    """A request was rejected by client-side or server-side validation."""


class CoreApiConflictError(CoreApiError):
    """An idempotency key was reused with a different payload."""


class CoreApiUnavailableError(CoreApiError):
    """Core is running but the requested operation is unavailable."""


@dataclass(frozen=True, slots=True)
class HealthCheckRecord:
    name: str
    status: str
    detail: str


@dataclass(frozen=True, slots=True)
class HealthStatus:
    status: str
    state: str
    checks: tuple[HealthCheckRecord, ...]


@dataclass(frozen=True, slots=True)
class TaskStepRecord:
    step_id: str
    capability_id: str
    state: str
    outcome: str | None
    error: str | None
    output: Any = None
    input: dict[str, Any] = field(default_factory=dict)
    review_preview: str = ""
    expected_outcome: str = ""
    dependencies: tuple[str, ...] = ()
    risk: str = "low"
    approval_required: bool = False


@dataclass(frozen=True, slots=True)
class TaskRecord:
    task_id: str
    objective_id: str
    title: str
    state: str
    started_at: str | None
    finished_at: str | None
    result_summary: str | None
    failure_code: str | None
    steps: tuple[TaskStepRecord, ...]
    cancellation_status: str = "none"
    recovery_safe: bool = True
    request: str = ""
    plan_hash: str = ""
    approved_plan_hash: str = ""
    approval_status: str = "not_requested"

    @property
    def progress(self) -> tuple[int, int]:
        return sum(step.state == "completed" for step in self.steps), len(self.steps)


@dataclass(frozen=True, slots=True)
class ConversationRecord:
    conversation_id: str
    title: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ApiEvent:
    event_id: str
    sequence: int
    type: str
    payload: dict[str, object]
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class Snapshot:
    schema_version: int
    state: str
    status: str
    version: str
    agent_mock: bool
    agent_detail: str
    model_mock: bool
    model_state: str
    tasks: tuple[TaskRecord, ...]
    event_cursor: int
    latest_sequence: int
    autonomy: str = ""
    autonomy_policy: str = ""
    model_display_state: str = ""


class CoreApiClient:
    """Authenticated, typed client for the loopback Orion Core API."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str,
        timeout: float = DEFAULT_TIMEOUT,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "http" or parts.hostname not in LOOPBACK_HOSTS:
            raise CoreApiConfigError("Core API URL must be an http loopback URL")
        if parts.username is not None or parts.password is not None:
            raise CoreApiConfigError("Core API URL must not embed credentials")
        if parts.port is None:
            raise CoreApiConfigError("Core API URL must include a port")
        if parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise CoreApiConfigError("Core API URL must not include a path or query")
        if not isinstance(token, str) or not token.strip():
            raise CoreApiConfigError("Core API token must be a non-empty string")
        if timeout <= 0:
            raise CoreApiConfigError("timeout must be positive")
        if max_attempts < 1:
            raise CoreApiConfigError("max_attempts must be positive")

        self._base_url = f"http://{parts.hostname}:{parts.port}"
        self._token = token
        self._timeout = timeout
        self._max_attempts = max_attempts
        self._closed = False
        self._stream_lock = threading.Lock()
        self._stream_response: Any | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    def close(self) -> None:
        """Invalidate the client and interrupt any active event stream."""
        self._closed = True
        self.close_stream()

    def close_stream(self) -> None:
        """Close the active event stream, if any, to unblock its reader."""
        with self._stream_lock:
            response = self._stream_response
            self._stream_response = None
        if response is not None:
            # Closing an already-broken socket must not mask shutdown.
            with contextlib.suppress(Exception):
                response.close()

    # -- operations --------------------------------------------------------

    def health(self) -> HealthStatus:
        payload = self._request("GET", HEALTH_PATH)
        checks = payload.get("checks")
        if not isinstance(checks, list):
            raise CoreApiProtocolError("health.checks must be a list")
        return HealthStatus(
            status=_as_str(payload, "status"),
            state=_as_str(payload, "state"),
            checks=tuple(
                HealthCheckRecord(
                    name=_as_str(item, "name", context="health check"),
                    status=_as_str(item, "status", context="health check"),
                    detail=_as_str(item, "detail", context="health check"),
                )
                for item in _objects(checks, context="health check")
            ),
        )

    def snapshot(self) -> Snapshot:
        payload = self._request("GET", SNAPSHOT_PATH)
        schema = _as_int(payload, "schema_version")
        if schema != SCHEMA_VERSION:
            raise CoreApiProtocolError(f"unsupported snapshot schema version: {schema}")
        agent = _as_object(payload, "agent")
        model = _as_object(payload, "model")
        events = _as_object(payload, "events")
        tasks = payload.get("tasks")
        if not isinstance(tasks, list):
            raise CoreApiProtocolError("snapshot.tasks must be a list")
        return Snapshot(
            schema_version=schema,
            state=_as_str(payload, "state"),
            status=_as_str(payload, "status"),
            version=_as_str(payload, "version"),
            agent_mock=_as_bool(agent, "mock"),
            agent_detail=_as_str(agent, "detail"),
            model_mock=_as_bool(model, "mock"),
            model_state=_as_str(model, "state"),
            tasks=tuple(_parse_task(item) for item in _objects(tasks, context="task")),
            event_cursor=_as_int(events, "cursor"),
            latest_sequence=_as_int(events, "latest_sequence"),
            autonomy=str(payload.get("autonomy") or ""),
            autonomy_policy=str(payload.get("autonomy_policy") or ""),
            model_display_state=str(model.get("display_state") or _as_str(model, "state")),
        )

    def events(self, *, after: int = 0, limit: int = DEFAULT_EVENT_PAGE) -> EventPage:
        if after < 0 or not 1 <= limit <= MAX_EVENT_PAGE:
            raise CoreApiValidationError("invalid event cursor or page size")
        payload = self._request(
            "GET", EVENTS_PATH, query={"after": str(after), "limit": str(limit)}
        )
        raw_events = payload.get("events")
        if not isinstance(raw_events, list):
            raise CoreApiProtocolError("events must be a list")
        return EventPage(
            events=tuple(_parse_event_item(item) for item in _objects(raw_events, context="event")),
            next_cursor=_as_int(payload, "next_cursor"),
            latest_sequence=_as_int(payload, "latest_sequence"),
            gap=_as_bool(payload, "gap"),
        )

    def stream_events(
        self,
        *,
        after: int = 0,
        on_event: Callable[[OrionEvent], None],
        on_gap: Callable[[int], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        """Consume the live SSE event stream until stopped or disconnected.

        ``on_event`` receives each validated event on the calling thread. A
        ``gap`` notification means the retained history no longer covers
        ``after``; the caller must reload the authoritative snapshot. Returns
        normally when ``stop_event`` is set; any other end raises a typed
        transport error so the caller can resync and reconnect.
        """
        if after < 0:
            raise CoreApiValidationError("invalid event cursor")
        if self._closed:
            raise CoreApiTransportError("client is closed")
        url = self._base_url + EVENTS_STREAM_PATH + "?" + urlencode({"after": str(after)})
        request = Request(
            url,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "text/event-stream",
                "Cache-Control": "no-cache",
            },
            method="GET",
        )
        try:
            response = urlopen(request, timeout=STREAM_READ_TIMEOUT)
        except HTTPError as error:
            raise _http_error(error.code, _decode(error.read())) from error
        except (URLError, TimeoutError, OSError) as error:
            raise CoreApiTransportError(
                f"Core event stream unreachable: {type(error).__name__}"
            ) from error
        with self._stream_lock:
            if self._closed:
                response.close()
                raise CoreApiTransportError("client is closed")
            self._stream_response = response
        event_name = "message"
        data_lines: list[str] = []
        try:
            for raw in response:
                if stop_event is not None and stop_event.is_set():
                    return
                line = raw.decode("utf-8").rstrip("\r\n")
                if not line:
                    if data_lines:
                        self._dispatch_sse(event_name, "\n".join(data_lines), on_event, on_gap)
                    event_name, data_lines = "message", []
                    continue
                if line.startswith(":"):
                    continue
                field_name, _, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field_name == "event":
                    event_name = value
                elif field_name == "data":
                    data_lines.append(value)
            if stop_event is not None and stop_event.is_set():
                return
            raise CoreApiTransportError("Core event stream ended unexpectedly")
        except CoreApiError:
            raise
        except (OSError, ValueError) as error:
            if stop_event is not None and stop_event.is_set():
                return
            if self._closed:
                raise CoreApiTransportError("client is closed") from error
            raise CoreApiTransportError(
                f"Core event stream failed: {type(error).__name__}"
            ) from error
        finally:
            with self._stream_lock:
                if self._stream_response is response:
                    self._stream_response = None
            with contextlib.suppress(Exception):
                response.close()

    def _dispatch_sse(
        self,
        event_name: str,
        data: str,
        on_event: Callable[[OrionEvent], None],
        on_gap: Callable[[int], None] | None,
    ) -> None:
        payload = _decode(data.encode("utf-8"))
        if event_name == "core-event":
            on_event(_parse_event_item(payload))
        elif event_name == "gap" and on_gap is not None:
            on_gap(_as_int(payload, "latest_sequence"))
        # Unknown named events are ignored for forward compatibility; they are
        # notifications, never authoritative state.

    def submit_objective(
        self, request: str, *, request_id: str, idempotency_key: str | None = None
    ) -> TaskRecord:
        if not isinstance(request, str) or not request.strip():
            raise CoreApiValidationError("request must be a non-empty string")
        if len(request) > MAX_OBJECTIVE_LENGTH:
            raise CoreApiValidationError("request exceeds the allowed length")
        resolved_id = _identifier(request_id)
        key = idempotency_key or resolved_id
        body: dict[str, Any] = {"request": request, "request_id": resolved_id}
        if idempotency_key is not None:
            body["idempotency_key"] = _identifier(idempotency_key)
        payload = self._request(
            "POST", OBJECTIVES_PATH, body=body, idempotency_key=key, request_id=resolved_id
        )
        return _parse_task(payload)

    def run_task(
        self, task_id: str, *, request_id: str | None = None, idempotency_key: str | None = None
    ) -> TaskRecord:
        return self._task_action(
            "run", task_id, request_id=request_id, idempotency_key=idempotency_key
        )

    def cancel_task(
        self, task_id: str, *, request_id: str | None = None, idempotency_key: str | None = None
    ) -> TaskRecord:
        return self._task_action(
            "cancel", task_id, request_id=request_id, idempotency_key=idempotency_key
        )

    def approve_task(
        self, task_id: str, plan_hash: str, *, request_id: str | None = None
    ) -> TaskRecord:
        if (
            not isinstance(plan_hash, str)
            or len(plan_hash) != 64
            or any(character not in "0123456789abcdef" for character in plan_hash)
        ):
            raise CoreApiValidationError("plan_hash must be a SHA-256 hex digest")
        return self._task_action(
            "approve", task_id, request_id=request_id, idempotency_key=None, plan_hash=plan_hash
        )

    def reject_task(self, task_id: str, *, request_id: str | None = None) -> TaskRecord:
        return self._task_action("reject", task_id, request_id=request_id, idempotency_key=None)

    def objective_tasks(self, objective_id: str) -> tuple[TaskRecord, ...]:
        identifier = _identifier(objective_id)
        payload = self._request("GET", f"{OBJECTIVES_PATH}/{quote(identifier, safe='')}/tasks")
        tasks = payload.get("tasks")
        if not isinstance(tasks, list):
            raise CoreApiProtocolError("tasks must be a list")
        return tuple(_parse_task(item) for item in _objects(tasks, context="task"))

    def resident_ai_status(self) -> dict[str, Any]:
        return self._request("GET", "/resident-ai/status")

    # -- permission gateway ------------------------------------------------

    def permissions_state(self) -> dict[str, Any]:
        return self._request("GET", PERMISSIONS_STATE_PATH)

    def set_permissions_policy(self, policy: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(policy, dict):
            raise CoreApiValidationError("policy must be a JSON object")
        return self._request("POST", PERMISSIONS_POLICY_PATH, body={"policy": policy})

    def list_approvals(self) -> tuple[dict[str, Any], ...]:
        payload = self._request("GET", PERMISSIONS_APPROVALS_PATH)
        values = payload.get("approvals")
        if not isinstance(values, list):
            raise CoreApiProtocolError("approvals must be a list")
        return tuple(_objects(values, context="approval"))

    def list_grants(self) -> tuple[dict[str, Any], ...]:
        payload = self._request("GET", PERMISSIONS_GRANTS_PATH)
        values = payload.get("grants")
        if not isinstance(values, list):
            raise CoreApiProtocolError("grants must be a list")
        return tuple(_objects(values, context="grant"))

    def audit_records(self, *, limit: int = 50) -> tuple[dict[str, Any], ...]:
        if not 1 <= limit <= 500:
            raise CoreApiValidationError("audit limit must be between 1 and 500")
        payload = self._request("GET", PERMISSIONS_AUDIT_PATH, query={"limit": str(int(limit))})
        values = payload.get("audit")
        if not isinstance(values, list):
            raise CoreApiProtocolError("audit must be a list")
        return tuple(_objects(values, context="audit record"))

    def approve_permission(self, approval_id: str) -> dict[str, Any]:
        identifier = _identifier(approval_id)
        return self._request(
            "POST",
            f"/permissions/approvals/{quote(identifier, safe='')}/approve",
            body={},
        )

    def deny_permission(self, approval_id: str) -> dict[str, Any]:
        identifier = _identifier(approval_id)
        return self._request(
            "POST",
            f"/permissions/approvals/{quote(identifier, safe='')}/deny",
            body={},
        )

    def revoke_approval(self, approval_id: str) -> bool:
        identifier = _identifier(approval_id)
        payload = self._request(
            "POST",
            f"/permissions/approvals/{quote(identifier, safe='')}/revoke",
            body={},
        )
        return bool(payload.get("changed", False))

    def revoke_grant(self, grant_id: str) -> bool:
        identifier = _identifier(grant_id)
        payload = self._request(
            "POST",
            f"/permissions/grants/{quote(identifier, safe='')}/revoke",
            body={},
        )
        return bool(payload.get("changed", False))

    # -- learning pipeline -------------------------------------------------

    def learning_state(self) -> dict[str, Any]:
        return self._request("GET", LEARNING_STATE_PATH)

    def learning_experiences(self) -> tuple[dict[str, Any], ...]:
        return self._object_list(LEARNING_EXPERIENCES_PATH, "experiences")

    def learning_datasets(self) -> tuple[dict[str, Any], ...]:
        return self._object_list(LEARNING_DATASETS_PATH, "datasets")

    def learning_runs(self) -> tuple[dict[str, Any], ...]:
        return self._object_list(LEARNING_RUNS_PATH, "runs")

    def learning_evaluations(self) -> tuple[dict[str, Any], ...]:
        return self._object_list(LEARNING_EVALUATIONS_PATH, "evaluations")

    def learning_promotions(self) -> tuple[dict[str, Any], ...]:
        return self._object_list(LEARNING_PROMOTIONS_PATH, "promotions")

    def learning_run(self, run_id: str) -> dict[str, Any]:
        identifier = _identifier(run_id)
        return self._request("GET", f"{LEARNING_RUNS_PATH}/{quote(identifier, safe='')}")

    def cancel_learning_run(self, run_id: str) -> dict[str, Any]:
        identifier = _identifier(run_id)
        return self._request(
            "POST",
            f"{LEARNING_RUNS_PATH}/{quote(identifier, safe='')}/cancel",
            body={},
        )

    def _object_list(self, path: str, key: str) -> tuple[dict[str, Any], ...]:
        payload = self._request("GET", path)
        values = payload.get(key)
        if not isinstance(values, list):
            raise CoreApiProtocolError(f"{key} must be a list")
        return tuple(_objects(values, context=key))

    # -- voice -------------------------------------------------------------

    def voice_state(self) -> dict[str, Any]:
        return self._request("GET", VOICE_STATE_PATH)

    def voice_push_to_talk_start(self) -> dict[str, Any]:
        return self._request("POST", VOICE_PTT_START_PATH, body={})

    def voice_push_to_talk_stop(self) -> dict[str, Any]:
        return self._request("POST", VOICE_PTT_STOP_PATH, body={})

    def voice_submit_transcription(self, transcript: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(transcript, dict):
            raise CoreApiValidationError("transcript must be a JSON object")
        return self._request("POST", VOICE_SUBMIT_TRANSCRIPTION_PATH, body=transcript)

    def voice_stop_speaking(self) -> dict[str, Any]:
        return self._request("POST", VOICE_STOP_SPEAKING_PATH, body={})

    # -- delegation --------------------------------------------------------

    def delegation_state(self) -> dict[str, Any]:
        return self._request("GET", DELEGATION_STATE_PATH)

    def delegation_tasks(self) -> tuple[dict[str, Any], ...]:
        return self._object_list(DELEGATION_TASKS_PATH, "tasks")

    def delegation_task(self, task_id: str) -> dict[str, Any]:
        identifier = _identifier(task_id)
        return self._request("GET", f"{DELEGATION_TASKS_PATH}/{quote(identifier, safe='')}")

    def cancel_delegation_task(self, task_id: str) -> dict[str, Any]:
        identifier = _identifier(task_id)
        return self._request(
            "POST",
            f"{DELEGATION_TASKS_PATH}/{quote(identifier, safe='')}/cancel",
            body={},
        )

    def verify_delegation_task(self, task_id: str) -> dict[str, Any]:
        identifier = _identifier(task_id)
        return self._request(
            "GET",
            f"{DELEGATION_TASKS_PATH}/{quote(identifier, safe='')}/verification",
        )

    def submit_delegation(
        self,
        payload: dict[str, Any],
        *,
        parent_task_id: str | None = None,
        approval_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise CoreApiValidationError("delegation payload must be a JSON object")
        body = dict(payload)
        if parent_task_id is not None:
            body["parent_task_id"] = _identifier(parent_task_id)
        if approval_id is not None:
            body["approval_id"] = _identifier(approval_id)
        return self._request("POST", DELEGATION_TASKS_PATH, body=body)

    # -- gaming ------------------------------------------------------------

    def gaming_state(self) -> dict[str, Any]:
        return self._request("GET", GAMING_STATE_PATH)

    def gaming_episodes(self) -> tuple[dict[str, Any], ...]:
        return self._object_list(GAMING_EPISODES_PATH, "episodes")

    def gaming_episode(self, episode_id: str) -> dict[str, Any]:
        identifier = _identifier(episode_id)
        return self._request("GET", f"{GAMING_EPISODES_PATH}/{quote(identifier, safe='')}")

    def conversations(self) -> tuple[ConversationRecord, ...]:
        payload = self._request("GET", "/conversations")
        values = payload.get("conversations")
        if not isinstance(values, list):
            raise CoreApiProtocolError("conversations must be a list")
        return tuple(_parse_conversation(item) for item in _objects(values, context="conversation"))

    def create_conversation(self, title: str = "New conversation") -> ConversationRecord:
        if not isinstance(title, str) or len(title) > 120:
            raise CoreApiValidationError("conversation title must be at most 120 characters")
        payload = self._request("POST", "/conversations", body={"title": title})
        return _parse_conversation(_as_object(payload, "conversation"))

    def conversation(self, conversation_id: str) -> dict[str, Any]:
        identifier = _identifier(conversation_id)
        return self._request("GET", f"/conversations/{quote(identifier, safe='')}")

    def cancel_conversation(self, conversation_id: str) -> bool:
        identifier = _identifier(conversation_id)
        payload = self._request(
            "POST", f"/conversations/{quote(identifier, safe='')}/cancel", body={}
        )
        return _as_bool(payload, "accepted")

    def stream_conversation_message(
        self,
        conversation_id: str,
        message: str,
        *,
        on_delta: Callable[[str], None],
    ) -> dict[str, Any]:
        identifier = _identifier(conversation_id)
        if not isinstance(message, str) or not message.strip() or len(message) > 20_000:
            raise CoreApiValidationError("message must contain 1–20000 characters")
        path = f"/conversations/{quote(identifier, safe='')}/messages"
        body = json.dumps({"message": message}, ensure_ascii=False).encode("utf-8")
        request = Request(
            self._base_url + path,
            data=body,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/x-ndjson",
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            },
            method="POST",
        )
        if self._closed:
            raise CoreApiTransportError("client is closed")
        try:
            with urlopen(request, timeout=max(self._timeout, 300.0)) as response:
                for line in response:
                    if not line.strip():
                        continue
                    event = _decode(line)
                    kind = _as_str(event, "type", context="stream event")
                    if kind == "delta":
                        on_delta(_as_str(event, "text", context="stream delta"))
                    elif kind == "error":
                        raise CoreApiUnavailableError(
                            "generation_error", _as_str(event, "message", context="stream error")
                        )
                    elif kind == "done":
                        return event
                    else:
                        raise CoreApiProtocolError(f"unknown conversation stream event: {kind}")
        except HTTPError as error:
            raise _http_error(error.code, _decode(error.read())) from error
        except CoreApiError:
            raise
        except (URLError, TimeoutError, OSError) as error:
            raise CoreApiTransportError(
                f"Core conversation stream failed: {type(error).__name__}"
            ) from error
        raise CoreApiProtocolError("conversation stream ended without a completion event")

    # -- internals ---------------------------------------------------------

    def _task_action(
        self,
        action: str,
        task_id: str,
        *,
        request_id: str | None,
        idempotency_key: str | None,
        plan_hash: str | None = None,
    ) -> TaskRecord:
        identifier = _identifier(task_id)
        resolved_id = _identifier(request_id or uuid.uuid4().hex)
        key = idempotency_key or f"{action}:{identifier}:{resolved_id}"
        body: dict[str, Any] = {"task_id": identifier, "request_id": resolved_id}
        if plan_hash is not None:
            body["plan_hash"] = plan_hash
        if idempotency_key is not None:
            body["idempotency_key"] = _identifier(idempotency_key)
        path = f"{OBJECTIVES_PATH}/{quote(identifier, safe='')}/{action}"
        payload = self._request(
            "POST", path, body=body, idempotency_key=key, request_id=resolved_id
        )
        return _parse_task(payload)

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, str] | None = None,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if self._closed:
            raise CoreApiTransportError("client is closed")
        url = self._base_url + path
        if query:
            url += "?" + urlencode(query)
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "X-Request-ID": request_id or uuid.uuid4().hex,
            "X-Schema-Version": str(SCHEMA_VERSION),
        }
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
            headers["Idempotency-Key"] = idempotency_key or _fingerprint(method, path, body)
        request = Request(url, data=data, headers=headers, method=method)

        # GETs and operations carrying an idempotency key are safe to retry on
        # a transport failure. Other POSTs are never blindly replayed.
        attempts = self._max_attempts if method == "GET" or idempotency_key is not None else 1
        for attempt in range(attempts):
            try:
                with urlopen(request, timeout=self._timeout) as response:
                    return _decode(response.read())
            except HTTPError as error:
                raise _http_error(error.code, _decode(error.read())) from error
            except (URLError, TimeoutError, OSError) as error:
                if attempt + 1 >= attempts:
                    raise CoreApiTransportError(
                        f"Core API unreachable: {type(error).__name__}"
                    ) from error
                time.sleep(0.01 * (attempt + 1))
        raise CoreApiTransportError("Core API request failed")  # pragma: no cover - defensive


def _parse_event_item(item: dict[str, Any]) -> OrionEvent:
    """Validate one serialized event from a page or a stream frame."""
    timestamp = _as_str(item, "timestamp", context="event")
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError as error:
        raise CoreApiProtocolError("event timestamp is not ISO-8601") from error
    event_payload = item.get("payload")
    if not isinstance(event_payload, dict):
        raise CoreApiProtocolError("event.payload must be an object")
    return OrionEvent(
        event_id=_as_str(item, "event_id", context="event"),
        sequence=_as_int(item, "sequence", context="event"),
        type=_as_str(item, "type", context="event"),
        payload=dict(event_payload),
        timestamp=moment,
    )


def _fingerprint(method: str, path: str, body: dict[str, Any]) -> str:
    """Stable derived header for POSTs without a caller-supplied key."""
    canonical = json.dumps({"method": method, "path": path, "body": body}, sort_keys=True)
    return "auto-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _decode(raw: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CoreApiProtocolError("Core API returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise CoreApiProtocolError("Core API response must be a JSON object")
    return payload


def _http_error(status: int, payload: dict[str, Any]) -> CoreApiError:
    code = str(payload.get("error", "api_error"))
    message = str(payload.get("message", code))
    if status in (401, 403):
        return CoreApiAuthError(code, message, status=status)
    if status in (400, 413, 415, 422):
        return CoreApiValidationError(code, message, status=status)
    if status == 409:
        return CoreApiConflictError(code, message, status=status)
    if status in (503, 504):
        return CoreApiUnavailableError(code, message, status=status)
    return CoreApiError(code, message, status=status)


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_ID_LENGTH:
        raise CoreApiValidationError("identifier must be a bounded string")
    if any(character.isspace() or ord(character) < 32 for character in value):
        raise CoreApiValidationError("identifier contains invalid characters")
    return value


def _as_object(payload: dict[str, Any], key: str) -> dict[str, Any]:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise CoreApiProtocolError(f"{key} must be an object")
    return value


def _objects(values: list[object], *, context: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for value in values:
        if not isinstance(value, dict):
            raise CoreApiProtocolError(f"{context} entry must be an object")
        result.append(value)
    return result


def _as_str(payload: dict[str, Any], key: str, *, context: str = "response") -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise CoreApiProtocolError(f"{context}.{key} must be a string")
    return value


def _as_int(payload: dict[str, Any], key: str, *, context: str = "response") -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise CoreApiProtocolError(f"{context}.{key} must be an integer")
    return value


def _as_bool(payload: dict[str, Any], key: str, *, context: str = "response") -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise CoreApiProtocolError(f"{context}.{key} must be a boolean")
    return value


def _optional_str(payload: dict[str, Any], key: str, *, context: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise CoreApiProtocolError(f"{context}.{key} must be a string or null")
    return value


def _parse_task(payload: dict[str, Any]) -> TaskRecord:
    steps = payload.get("steps")
    if not isinstance(steps, list):
        raise CoreApiProtocolError("task.steps must be a list")
    return TaskRecord(
        task_id=_as_str(payload, "task_id", context="task"),
        objective_id=_as_str(payload, "objective_id", context="task"),
        title=_as_str(payload, "title", context="task"),
        state=_as_str(payload, "state", context="task"),
        started_at=_optional_str(payload, "started_at", context="task"),
        finished_at=_optional_str(payload, "finished_at", context="task"),
        result_summary=_optional_str(payload, "result_summary", context="task"),
        failure_code=_optional_str(payload, "failure_code", context="task"),
        request=str(payload.get("request", "")),
        plan_hash=str(payload.get("plan_hash", "")),
        approved_plan_hash=str(payload.get("approved_plan_hash", "")),
        approval_status=str(payload.get("approval_status", "not_requested")),
        cancellation_status=_as_str(payload, "cancellation_status", context="task"),
        recovery_safe=_as_bool(payload, "recovery_safe", context="task"),
        steps=tuple(
            TaskStepRecord(
                step_id=_as_str(step, "step_id", context="task step"),
                capability_id=_as_str(step, "capability_id", context="task step"),
                state=_as_str(step, "state", context="task step"),
                outcome=_optional_str(step, "outcome", context="task step"),
                error=_optional_str(step, "error", context="task step"),
                output=step.get("output"),
                input=step.get("input", {}) if isinstance(step.get("input", {}), dict) else {},
                review_preview=str(step.get("review_preview", "")),
                expected_outcome=str(step.get("expected_outcome", "")),
                dependencies=tuple(str(v) for v in step.get("dependencies", [])),
                risk=str(step.get("risk", "low")),
                approval_required=bool(step.get("approval_required", False)),
            )
            for step in _objects(steps, context="task step")
        ),
    )


def _parse_conversation(payload: dict[str, Any]) -> ConversationRecord:
    return ConversationRecord(
        conversation_id=_as_str(payload, "conversation_id", context="conversation"),
        title=_as_str(payload, "title", context="conversation"),
        created_at=_as_str(payload, "created_at", context="conversation"),
        updated_at=_as_str(payload, "updated_at", context="conversation"),
    )
