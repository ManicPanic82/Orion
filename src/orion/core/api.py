"""Loopback-only HTTP API for Orion Core.

The API serves health, an authoritative snapshot, an event-resync cursor, and
the objective pipeline (submit objectives through the resident agent and run or
cancel tasks). It binds to loopback only and is authenticated with a bearer
token. Events are notifications; the snapshot and the durable stores are the
authoritative state.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

if TYPE_CHECKING:  # pragma: no cover - typing only
    from orion.core.service import OrionCore

__all__ = [
    "ALLOWED_PATHS",
    "DEFAULT_EVENT_PAGE",
    "EVENTS_PATH",
    "EVENTS_STREAM_PATH",
    "HEALTH_PATH",
    "HOST",
    "LOOPBACK_HOSTS",
    "MAX_BODY_BYTES",
    "MAX_EVENT_PAGE",
    "MAX_IDEMPOTENCY_ENTRIES",
    "MAX_OBJECTIVE_LENGTH",
    "OBJECTIVES_PATH",
    "SCHEMA_VERSION",
    "SNAPSHOT_PATH",
    "ApiError",
    "OrionApiServer",
]


HOST = "127.0.0.1"
LOOPBACK_HOSTS: frozenset[str] = frozenset({HOST, "localhost", "::1"})
SCHEMA_VERSION = 1
MAX_BODY_BYTES = 64 * 1024
MAX_OBJECTIVE_LENGTH = 2_000
MAX_ID_LENGTH = 128
MAX_IDEMPOTENCY_ENTRIES = 512
DEFAULT_EVENT_PAGE = 50
MAX_EVENT_PAGE = 200
# A live event stream stays quiet between notifications. Heartbeats keep the
# client read alive and bound how long a stopped stream can take to notice:
# urllib cannot interrupt a blocked read from another thread, so the heartbeat
# is the stop-latency ceiling.
STREAM_HEARTBEAT_SECONDS = 1.0
STREAM_POLL_SECONDS = 0.2

HEALTH_PATH = "/health"
SNAPSHOT_PATH = "/snapshot"
EVENTS_PATH = "/events"
EVENTS_STREAM_PATH = "/events/stream"
OBJECTIVES_PATH = "/objectives"
PERMISSIONS_STATE_PATH = "/permissions/state"
PERMISSIONS_POLICY_PATH = "/permissions/policy"
PERMISSIONS_APPROVALS_PATH = "/permissions/approvals"
PERMISSIONS_GRANTS_PATH = "/permissions/grants"
PERMISSIONS_AUDIT_PATH = "/permissions/audit"
LEARNING_STATE_PATH = "/learning/state"
LEARNING_EXPERIENCES_PATH = "/learning/experiences"
LEARNING_DATASETS_PATH = "/learning/datasets"
LEARNING_RUNS_PATH = "/learning/runs"
LEARNING_EVALUATIONS_PATH = "/learning/evaluations"
LEARNING_PROMOTIONS_PATH = "/learning/promotions"
VOICE_STATE_PATH = "/voice/state"
VOICE_PTT_START_PATH = "/voice/push-to-talk/start"
VOICE_PTT_STOP_PATH = "/voice/push-to-talk/stop"
VOICE_SUBMIT_TRANSCRIPTION_PATH = "/voice/submit-transcription"
VOICE_STOP_SPEAKING_PATH = "/voice/stop-speaking"
DELEGATION_STATE_PATH = "/delegation/state"
DELEGATION_TASKS_PATH = "/delegation/tasks"
GAMING_STATE_PATH = "/gaming/state"
GAMING_EPISODES_PATH = "/gaming/episodes"
ALLOWED_PATHS: frozenset[str] = frozenset(
    {
        HEALTH_PATH,
        SNAPSHOT_PATH,
        EVENTS_PATH,
        EVENTS_STREAM_PATH,
        OBJECTIVES_PATH,
        "/objectives/{id}/tasks",
        "/objectives/{id}/run",
        "/objectives/{id}/cancel",
        "/objectives/{id}/approve",
        "/objectives/{id}/reject",
        "/conversations",
        "/conversations/{id}",
        "/conversations/{id}/messages",
        "/conversations/{id}/cancel",
        "/resident-ai/status",
        PERMISSIONS_STATE_PATH,
        PERMISSIONS_POLICY_PATH,
        PERMISSIONS_APPROVALS_PATH,
        PERMISSIONS_GRANTS_PATH,
        PERMISSIONS_AUDIT_PATH,
        "/permissions/approvals/{id}/approve",
        "/permissions/approvals/{id}/deny",
        "/permissions/approvals/{id}/revoke",
        "/permissions/grants/{id}/revoke",
        LEARNING_STATE_PATH,
        LEARNING_EXPERIENCES_PATH,
        LEARNING_DATASETS_PATH,
        LEARNING_RUNS_PATH,
        LEARNING_EVALUATIONS_PATH,
        LEARNING_PROMOTIONS_PATH,
        "/learning/runs/{id}",
        "/learning/runs/{id}/cancel",
        VOICE_STATE_PATH,
        VOICE_PTT_START_PATH,
        VOICE_PTT_STOP_PATH,
        VOICE_SUBMIT_TRANSCRIPTION_PATH,
        VOICE_STOP_SPEAKING_PATH,
        DELEGATION_STATE_PATH,
        DELEGATION_TASKS_PATH,
        "/delegation/tasks/{id}",
        "/delegation/tasks/{id}/cancel",
        "/delegation/tasks/{id}/verification",
        GAMING_STATE_PATH,
        GAMING_EPISODES_PATH,
        "/gaming/episodes/{id}",
    }
)

_OBJECTIVE_TASKS_RE = re.compile(r"/objectives/([^/]+)/tasks")
_OBJECTIVE_RUN_RE = re.compile(r"/objectives/([^/]+)/run")
_OBJECTIVE_CANCEL_RE = re.compile(r"/objectives/([^/]+)/cancel")
_OBJECTIVE_APPROVE_RE = re.compile(r"/objectives/([^/]+)/approve")
_OBJECTIVE_REJECT_RE = re.compile(r"/objectives/([^/]+)/reject")
_CONVERSATION_RE = re.compile(r"/conversations/([^/]+)")
_CONVERSATION_MESSAGES_RE = re.compile(r"/conversations/([^/]+)/messages")
_CONVERSATION_CANCEL_RE = re.compile(r"/conversations/([^/]+)/cancel")
_APPROVAL_ACTION_RE = re.compile(r"/permissions/approvals/([^/]+)/(approve|deny|revoke)")
_GRANT_REVOKE_RE = re.compile(r"/permissions/grants/([^/]+)/revoke")
_LEARNING_RUN_RE = re.compile(r"/learning/runs/([^/]+)")
_LEARNING_RUN_CANCEL_RE = re.compile(r"/learning/runs/([^/]+)/cancel")
_DELEGATION_TASK_RE = re.compile(r"/delegation/tasks/([^/]+)")
_DELEGATION_TASK_CANCEL_RE = re.compile(r"/delegation/tasks/([^/]+)/cancel")
_DELEGATION_TASK_VERIFICATION_RE = re.compile(r"/delegation/tasks/([^/]+)/verification")
_GAMING_EPISODE_RE = re.compile(r"/gaming/episodes/([^/]+)")


class ApiError(Exception):
    """Error that maps onto an HTTP status code."""

    def __init__(self, status: int, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


class _IdempotencyEntry(NamedTuple):
    fingerprint: str
    status: int
    payload: dict[str, Any]


class OrionApiServer(ThreadingHTTPServer):
    """Threaded HTTP server bound to loopback with Orion's rules applied."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], *, token: str, core: OrionCore | None = None):
        host = address[0]
        if host not in LOOPBACK_HOSTS:
            raise ValueError(f"Orion API may only bind to loopback, got {host!r}")
        super().__init__(address, _HealthHandler)
        self._token = token
        self._core = core
        self._health: dict[str, Any] = {"status": "unknown", "checks": []}
        self._thread: threading.Thread | None = None
        self._listening = False
        self._serving = threading.Event()
        self._idempotency: OrderedDict[str, _IdempotencyEntry] = OrderedDict()
        self._idempotency_lock = threading.Lock()
        self._stop_streams = threading.Event()

    @property
    def token(self) -> str:
        return self._token

    @property
    def core(self) -> OrionCore | None:
        return self._core

    @property
    def host(self) -> str:
        return self.server_address[0]

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def listening(self) -> bool:
        return self._listening

    @property
    def streams_stopped(self) -> bool:
        """Whether open push streams must terminate."""
        return self._stop_streams.is_set()

    @property
    def is_closed(self) -> bool:
        """Whether this server's listening socket has been permanently closed.

        ``server_close()`` cannot be undone on the same instance. Callers that
        restart a Core must construct a fresh server instead of reusing one
        whose socket is closed, otherwise ``serve_forever`` crashes in its
        background thread with an invalid file descriptor.
        """
        try:
            return self.socket.fileno() < 0
        except Exception:
            return True

    def set_health(self, payload: dict[str, Any]) -> None:
        """Publish the latest health payload to every connected client."""
        self._health = payload

    def start(self) -> None:
        """Serve requests in a background thread until :meth:`stop`."""
        if self.is_closed:
            raise RuntimeError("Core API server socket is closed; construct a new server")
        self._stop_streams.clear()
        self._serving.clear()
        self._listening = True
        # The stdlib serve loop only invokes service_actions() (and checks the
        # shutdown flag) after select() returns, so the default 0.5 s poll
        # interval adds ~0.5 s to both start() and stop(). A short interval
        # keeps those latencies bounded without measurable idle CPU cost.
        self._thread = threading.Thread(
            target=self.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="orion-core-api",
            daemon=True,
        )
        self._thread.start()
        if not self._serving.wait(timeout=2.0):
            raise RuntimeError("Core API server did not enter its serve loop")

    def service_actions(self) -> None:
        """Signal startup after serve_forever has registered its socket."""
        self._serving.set()

    def stop(self) -> None:
        """Stop serving, drain in-flight requests and release the socket.

        ``shutdown()`` only stops the serve loop; without ``server_close()`` the
        listening socket stays bound until garbage collection. That leaks a
        loopback port per Core start/stop and, on Windows, causes later
        ephemeral-port reuses to accept then abort connections.
        """
        # Open event streams hold a handler thread and its socket. Signal them
        # first so they stop writing before the listening socket is released.
        self._stop_streams.set()
        self.shutdown()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        self.server_close()
        self._listening = False

    # -- idempotency -------------------------------------------------------

    def idempotent_result(self, key: str, fingerprint: str) -> tuple[int, dict[str, Any]] | None:
        """Return a cached result, or raise on a conflicting payload."""
        with self._idempotency_lock:
            entry = self._idempotency.get(key)
            if entry is None:
                return None
            if not hmac.compare_digest(entry.fingerprint, fingerprint):
                raise ApiError(409, "idempotency_key_conflict")
            self._idempotency.move_to_end(key)
            return entry.status, dict(entry.payload)

    def remember_result(
        self, key: str, fingerprint: str, status: int, payload: dict[str, Any]
    ) -> None:
        """Cache a retryable POST result with bounded, oldest-first eviction."""
        with self._idempotency_lock:
            self._idempotency[key] = _IdempotencyEntry(fingerprint, status, dict(payload))
            self._idempotency.move_to_end(key)
            while len(self._idempotency) > MAX_IDEMPOTENCY_ENTRIES:
                self._idempotency.popitem(last=False)


class _HealthHandler(BaseHTTPRequestHandler):
    """Request handler enforcing Orion API rules."""

    server: OrionApiServer

    def do_GET(self) -> None:  # noqa: N802 - http.server convention
        path = urlsplit(self.path).path
        try:
            self._require_auth()
            self._require_size()
            if path == HEALTH_PATH:
                self._send_json(200, self.server._health)
                return
            if path == SNAPSHOT_PATH:
                core = self._require_core()
                self._send_json(200, core.snapshot_payload())
                return
            if path == EVENTS_PATH:
                core = self._require_core()
                after, limit = self._event_query()
                self._send_json(200, core.events_page(after=after, limit=limit))
                return
            if path == EVENTS_STREAM_PATH:
                core = self._require_core()
                after, _limit = self._event_query()
                self._stream_events(core, after)
                return
            if path == "/resident-ai/status":
                core = self._require_core()
                self._send_json(200, core.resident_ai_status())
                return
            if path == PERMISSIONS_STATE_PATH:
                core = self._require_core()
                self._send_json(200, core.permissions_state_payload())
                return
            if path == PERMISSIONS_APPROVALS_PATH:
                core = self._require_core()
                self._send_json(200, {"approvals": core.approvals_payload()})
                return
            if path == PERMISSIONS_GRANTS_PATH:
                core = self._require_core()
                self._send_json(200, {"grants": core.grants_payload()})
                return
            if path == PERMISSIONS_AUDIT_PATH:
                core = self._require_core()
                query = parse_qs(urlsplit(self.path).query)
                raw_limit = query.get("limit", ["50"])[0]
                try:
                    limit = int(raw_limit)
                except (TypeError, ValueError) as error:
                    raise ApiError(400, "invalid_query") from error
                if not 1 <= limit <= 500:
                    raise ApiError(400, "invalid_query")
                self._send_json(200, {"audit": core.audit_payload(limit)})
                return
            if path == LEARNING_STATE_PATH:
                core = self._require_core()
                self._send_json(200, core.learning_state_payload())
                return
            if path == VOICE_STATE_PATH:
                core = self._require_core()
                self._send_json(200, core.voice_state_payload())
                return
            if path == DELEGATION_STATE_PATH:
                core = self._require_core()
                self._send_json(200, core.delegation_state_payload())
                return
            if path == DELEGATION_TASKS_PATH:
                core = self._require_core()
                self._send_json(
                    200, {"tasks": self._delegation_call(core.delegation_tasks_payload)}
                )
                return
            match = _DELEGATION_TASK_VERIFICATION_RE.fullmatch(path)
            if match is not None:
                core = self._require_core()
                self._send_json(
                    200, self._delegation_call(core.verify_delegation_task, match.group(1))
                )
                return
            match = _DELEGATION_TASK_RE.fullmatch(path)
            if match is not None:
                core = self._require_core()
                self._send_json(
                    200, self._delegation_call(core.delegation_task_payload, match.group(1))
                )
                return
            if path == GAMING_STATE_PATH:
                core = self._require_core()
                self._send_json(200, core.gaming_state_payload())
                return
            if path == GAMING_EPISODES_PATH:
                core = self._require_core()
                self._send_json(200, {"episodes": core.gaming_episodes_payload()})
                return
            match = _GAMING_EPISODE_RE.fullmatch(path)
            if match is not None:
                core = self._require_core()
                try:
                    payload = core.gaming_episode_payload(match.group(1))
                except KeyError as error:
                    raise ApiError(404, "gaming_episode_not_found") from error
                self._send_json(200, payload)
                return
            if path == LEARNING_EXPERIENCES_PATH:
                core = self._require_core()
                self._send_json(200, {"experiences": core.learning_experiences_payload()})
                return
            if path == LEARNING_DATASETS_PATH:
                core = self._require_core()
                self._send_json(200, {"datasets": core.learning_datasets_payload()})
                return
            if path == LEARNING_RUNS_PATH:
                core = self._require_core()
                self._send_json(200, {"runs": core.learning_runs_payload()})
                return
            if path == LEARNING_EVALUATIONS_PATH:
                core = self._require_core()
                self._send_json(200, {"evaluations": core.learning_evaluations_payload()})
                return
            if path == LEARNING_PROMOTIONS_PATH:
                core = self._require_core()
                self._send_json(200, {"promotions": core.learning_promotions_payload()})
                return
            match = _LEARNING_RUN_RE.fullmatch(path)
            if match is not None:
                core = self._require_core()
                self._send_json(200, self._learning_run(core, match.group(1)))
                return
            if path == "/conversations":
                core = self._require_core()
                self._send_json(200, {"conversations": core.conversation_list_payload()})
                return
            match = _CONVERSATION_RE.fullmatch(path)
            if match is not None:
                core = self._require_core()
                conversation_id = self._identifier(match.group(1))
                try:
                    payload = core.conversation_payload(conversation_id)
                except KeyError as error:
                    raise ApiError(404, "conversation_not_found") from error
                self._send_json(200, payload)
                return
            match = _OBJECTIVE_TASKS_RE.fullmatch(path)
            if match is None:
                raise ApiError(404, "not_found")
            core = self._require_core()
            self._send_json(200, {"tasks": core.objective_tasks_payload(match.group(1))})
        except ApiError as error:
            self._send_json(error.status, {"error": error.code, "message": error.message})

    def do_POST(self) -> None:  # noqa: N802 - http.server convention
        path = urlsplit(self.path).path
        allowed = (
            path in (OBJECTIVES_PATH, PERMISSIONS_POLICY_PATH)
            or path == "/conversations"
            or path
            in (
                VOICE_PTT_START_PATH,
                VOICE_PTT_STOP_PATH,
                VOICE_SUBMIT_TRANSCRIPTION_PATH,
                VOICE_STOP_SPEAKING_PATH,
            )
            or _CONVERSATION_MESSAGES_RE.fullmatch(path) is not None
            or _CONVERSATION_CANCEL_RE.fullmatch(path) is not None
            or _OBJECTIVE_RUN_RE.fullmatch(path) is not None
            or _OBJECTIVE_CANCEL_RE.fullmatch(path) is not None
            or _OBJECTIVE_APPROVE_RE.fullmatch(path) is not None
            or _OBJECTIVE_REJECT_RE.fullmatch(path) is not None
            or _APPROVAL_ACTION_RE.fullmatch(path) is not None
            or _GRANT_REVOKE_RE.fullmatch(path) is not None
            or _LEARNING_RUN_CANCEL_RE.fullmatch(path) is not None
            or path == DELEGATION_TASKS_PATH
            or _DELEGATION_TASK_CANCEL_RE.fullmatch(path) is not None
        )
        if not allowed:
            self._send_json(404, {"error": "not_found"})
            return
        try:
            self._require_auth()
            self._require_size()
            core = self._require_core()
            body = self._read_json_body()
            if path == "/conversations":
                title = body.get("title", "New conversation")
                if not isinstance(title, str) or len(title) > 120:
                    raise ApiError(400, "invalid_title")
                self._send_json(201, {"conversation": core.create_conversation(title)})
                return
            conversation_match = _CONVERSATION_MESSAGES_RE.fullmatch(path)
            if conversation_match is not None:
                self._stream_conversation(core, self._identifier(conversation_match.group(1)), body)
                return
            cancel_match = _CONVERSATION_CANCEL_RE.fullmatch(path)
            if cancel_match is not None:
                cancelled = core.cancel_conversation(self._identifier(cancel_match.group(1)))
                self._send_json(200, {"accepted": cancelled})
                return
            approval_match = _APPROVAL_ACTION_RE.fullmatch(path)
            if approval_match is not None:
                self._permission_action(
                    core,
                    approval_match.group(2),
                    self._identifier(approval_match.group(1)),
                )
                return
            grant_match = _GRANT_REVOKE_RE.fullmatch(path)
            if grant_match is not None:
                changed = core.revoke_grant(self._identifier(grant_match.group(1)))
                self._send_json(200, {"changed": bool(changed)})
                return
            if path == PERMISSIONS_POLICY_PATH:
                policy_payload = body.get("policy")
                if not isinstance(policy_payload, dict):
                    raise ApiError(400, "invalid_policy", "policy must be a JSON object")
                try:
                    payload = core.set_autonomy_policy(policy_payload)
                except (TypeError, ValueError, KeyError) as error:
                    raise ApiError(400, "invalid_policy", str(error)[:200]) from error
                self._send_json(200, payload)
                return
            learning_cancel = _LEARNING_RUN_CANCEL_RE.fullmatch(path)
            if learning_cancel is not None:
                self._send_json(
                    200, self._learning_run(core, learning_cancel.group(1), cancel=True)
                )
                return
            if path == VOICE_PTT_START_PATH:
                self._send_json(200, core.voice_push_to_talk_start())
                return
            if path == VOICE_PTT_STOP_PATH:
                self._send_json(200, core.voice_push_to_talk_stop())
                return
            if path == VOICE_SUBMIT_TRANSCRIPTION_PATH:
                try:
                    payload = core.voice_submit_transcription(body)
                except ValueError as error:
                    raise ApiError(400, "invalid_transcript", str(error)[:200]) from error
                self._send_json(200, payload)
                return
            if path == VOICE_STOP_SPEAKING_PATH:
                self._send_json(200, core.voice_stop_speaking())
                return
            if path == DELEGATION_TASKS_PATH:
                self._send_json(200, self._delegation_call(core.submit_delegation, body))
                return
            delegation_cancel = _DELEGATION_TASK_CANCEL_RE.fullmatch(path)
            if delegation_cancel is not None:
                self._send_json(
                    200,
                    self._delegation_call(core.cancel_delegation_task, delegation_cancel.group(1)),
                )
                return
            if path == OBJECTIVES_PATH:
                self._submit_objective(core, body)
                return
            match = (
                _OBJECTIVE_RUN_RE.fullmatch(path)
                or _OBJECTIVE_CANCEL_RE.fullmatch(path)
                or _OBJECTIVE_APPROVE_RE.fullmatch(path)
                or _OBJECTIVE_REJECT_RE.fullmatch(path)
            )
            assert match is not None
            action = next(
                name
                for name, regex in (
                    ("run", _OBJECTIVE_RUN_RE),
                    ("cancel", _OBJECTIVE_CANCEL_RE),
                    ("approve", _OBJECTIVE_APPROVE_RE),
                    ("reject", _OBJECTIVE_REJECT_RE),
                )
                if regex.fullmatch(path)
            )
            self._run_or_cancel(core, body, action, match.group(1))
        except ApiError as error:
            self._send_json(error.status, {"error": error.code, "message": error.message})

    def do_PUT(self) -> None:  # noqa: N802 - http.server convention
        self._send_json(405, {"error": "method_not_allowed"})

    def do_DELETE(self) -> None:  # noqa: N802 - http.server convention
        self._send_json(405, {"error": "method_not_allowed"})

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib signature
        return

    # -- request handlers --------------------------------------------------

    def _submit_objective(self, core: OrionCore, body: dict[str, Any]) -> None:
        request = body.get("request")
        if not isinstance(request, str) or not request.strip():
            raise ApiError(400, "invalid_request", "request must be a non-empty string")
        if len(request) > MAX_OBJECTIVE_LENGTH:
            raise ApiError(413, "request_too_large", "request exceeds the allowed length")
        request_id = self._identifier(body.get("request_id"), default=uuid.uuid4().hex)
        key = self._idempotency_key(body) or request_id
        fingerprint = self._fingerprint("/objectives", body, request_id)
        cached = self.server.idempotent_result(key, fingerprint)
        if cached is not None:
            status, payload = cached
            self._send_json(status, payload)
            return
        task = core.accept_objective(request, request_id=request_id)
        if task.state.value == "created":
            from orion.tasks.manager import TaskOperationError

            try:
                core.start_task(task.task_id)
            except TaskOperationError:
                task = core.services.task_manager.get_task(task.task_id)
        payload = core.task_payload(task)
        self.server.remember_result(key, fingerprint, 200, payload)
        self._send_json(200, payload)

    def _run_or_cancel(
        self, core: OrionCore, body: dict[str, Any], action: str, path_task_id: str
    ) -> None:
        target = body.get("task_id") or path_task_id
        task_id = self._identifier(target)
        request_id = self._identifier(body.get("request_id"), default=uuid.uuid4().hex)
        key = self._idempotency_key(body) or f"{action}:{task_id}:{request_id}"
        fingerprint = self._fingerprint(f"/objectives/{task_id}/{action}", body, request_id)
        cached = self.server.idempotent_result(key, fingerprint)
        if cached is not None:
            status, payload = cached
            self._send_json(status, payload)
            return
        from orion.tasks.manager import TaskOperationError, TaskPlanChanged

        try:
            if action == "run":
                task = core.start_task(task_id)
            elif action == "cancel":
                task = core.cancel_task(task_id)
            elif action == "approve":
                plan_hash = body.get("plan_hash")
                if (
                    not isinstance(plan_hash, str)
                    or len(plan_hash) != 64
                    or any(character not in "0123456789abcdef" for character in plan_hash)
                ):
                    raise ApiError(400, "invalid_plan_hash")
                task = core.approve_task(task_id, plan_hash)
            else:
                task = core.reject_task(task_id)
        except TaskOperationError as error:
            from orion.tasks.manager import (
                TaskAlreadyRunning,
                TaskApprovalRequired,
                TaskIsTerminal,
                TaskNeedsRecovery,
            )

            if isinstance(error, TaskAlreadyRunning):
                raise ApiError(409, "task_already_running") from error
            if isinstance(error, TaskIsTerminal):
                raise ApiError(409, "task_terminal") from error
            if isinstance(error, TaskNeedsRecovery):
                raise ApiError(409, "task_needs_recovery") from error
            if isinstance(error, TaskApprovalRequired):
                raise ApiError(409, "task_approval_required") from error
            if isinstance(error, TaskPlanChanged):
                raise ApiError(409, "task_plan_changed") from error
            raise ApiError(409, "task_operation_conflict") from error
        payload = core.task_payload(task)
        self.server.remember_result(key, fingerprint, 200, payload)
        self._send_json(200, payload)

    def _permission_action(self, core: OrionCore, action: str, approval_id: str) -> None:
        from orion.core.service import PermissionActionError

        try:
            if action == "approve":
                payload: dict[str, Any] = core.approve_permission(approval_id)
            elif action == "deny":
                payload = core.deny_permission(approval_id)
            else:
                payload = {"changed": bool(core.revoke_approval(approval_id))}
        except PermissionActionError as error:
            status = 404 if error.code == "approval_not_found" else 409
            raise ApiError(status, error.code) from error
        self._send_json(200, payload)

    def _learning_run(
        self, core: OrionCore, run_id: str, *, cancel: bool = False
    ) -> dict[str, Any]:
        identifier = self._identifier(run_id)
        try:
            if cancel:
                return core.cancel_learning_run(identifier)
            return core.learning_run_payload(identifier)
        except KeyError as error:
            raise ApiError(404, "learning_run_not_found") from error
        except Exception as error:  # noqa: BLE001 - trainer failure is a conflict, not a 500
            raise ApiError(409, "learning_run_conflict", str(error)[:200]) from error

    def _delegation_call(self, call, *args):
        from orion.delegation.provider_real import DelegationRealError

        try:
            return call(*args)
        except KeyError as error:
            raise ApiError(404, "delegation_not_found") from error
        except DelegationRealError as error:
            raise ApiError(409, error.error_code, str(error)[:200]) from error
        except ValueError as error:
            raise ApiError(400, "invalid_delegation", str(error)[:200]) from error

    def _stream_conversation(
        self, core: OrionCore, conversation_id: str, body: dict[str, Any]
    ) -> None:
        text = body.get("message")
        if not isinstance(text, str) or not text.strip() or len(text) > 20_000:
            raise ApiError(400, "invalid_message")
        try:
            core.conversation_payload(conversation_id)
        except KeyError as error:
            raise ApiError(404, "conversation_not_found") from error
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        def write(payload: dict[str, object]) -> None:
            self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
            self.wfile.flush()

        try:
            result = core.stream_conversation_message(
                conversation_id,
                text,
                on_delta=lambda delta: write({"type": "delta", "text": delta}),
            )
            write({"type": "done", **result})
        except Exception as error:
            try:
                write({"type": "error", "message": str(error)[:1000]})
            except OSError:
                # A disconnected client no longer has a stream to receive errors.
                return

    def _stream_events(self, core: OrionCore, after: int) -> None:
        """Serve Core events as Server-Sent Events until the client leaves.

        Events are notifications only. ``id`` carries the sequence so a client
        can resume with ``?after=``; a ``gap`` event means retained history no
        longer covers the cursor and the client must reload the snapshot.
        """
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        cursor = after
        last_heartbeat = time.monotonic()
        try:
            self.wfile.write(b"retry: 1000\n: connected\n\n")
            self.wfile.flush()
            while not self.server.streams_stopped:
                page = core.events_page(after=cursor, limit=MAX_EVENT_PAGE)
                if page["gap"]:
                    self._write_sse(
                        "gap",
                        {
                            "latest_sequence": page["latest_sequence"],
                            "next_cursor": page["next_cursor"],
                        },
                    )
                    cursor = max(cursor, int(page["latest_sequence"]))
                for event in page["events"]:
                    self._write_sse("core-event", event, event_id=str(event["sequence"]))
                    cursor = max(cursor, int(event["sequence"]))
                next_cursor = int(page["next_cursor"])
                if next_cursor > cursor:
                    cursor = next_cursor
                now = time.monotonic()
                if now - last_heartbeat >= STREAM_HEARTBEAT_SECONDS:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_heartbeat = now
                if not page["events"] or cursor >= int(page["latest_sequence"]):
                    # Bounded sleep keeps shutdown responsive without busy-wait.
                    if self.server.streams_stopped:
                        return
                    time.sleep(STREAM_POLL_SECONDS)
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            # The client disconnected or the stream was closed on shutdown.
            return

    def _write_sse(
        self, event: str, payload: dict[str, Any], *, event_id: str | None = None
    ) -> None:
        lines = [f"event: {event}"]
        if event_id is not None:
            lines.append(f"id: {event_id}")
        data = json.dumps(payload, ensure_ascii=False)
        lines.append(f"data: {data}")
        self.wfile.write(("\n".join(lines) + "\n\n").encode("utf-8"))
        self.wfile.flush()

    # -- validation helpers ------------------------------------------------

    def _event_query(self) -> tuple[int, int]:
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_after = query.get("after", ["0"])
        raw_limit = query.get("limit", [str(DEFAULT_EVENT_PAGE)])
        if len(raw_after) != 1 or len(raw_limit) != 1:
            raise ApiError(400, "invalid_query", "duplicate cursor parameters")
        try:
            after = int(raw_after[0])
            limit = int(raw_limit[0])
        except ValueError as error:
            raise ApiError(400, "invalid_query", "cursor must be an integer") from error
        if after < 0 or not 1 <= limit <= MAX_EVENT_PAGE:
            raise ApiError(400, "invalid_query", "cursor or page size out of range")
        return after, limit

    def _identifier(self, value: object, *, default: str | None = None) -> str:
        if value is None and default is not None:
            return default
        if not isinstance(value, str) or not value or len(value) > MAX_ID_LENGTH:
            raise ApiError(400, "invalid_identifier", "identifier must be a bounded string")
        if any(character.isspace() or ord(character) < 32 for character in value):
            raise ApiError(400, "invalid_identifier", "identifier contains invalid characters")
        return value

    def _idempotency_key(self, body: dict[str, Any]) -> str | None:
        raw = self.headers.get("Idempotency-Key") or body.get("idempotency_key")
        if raw is None:
            return None
        return self._identifier(raw)

    def _fingerprint(self, path: str, body: dict[str, Any], request_id: str) -> str:
        canonical = json.dumps(
            {"path": path, "request_id": request_id, "body": body},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _require_auth(self) -> None:
        expected = f"Bearer {self.server.token}"
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(expected, supplied):
            raise ApiError(401, "unauthorized")

    def _require_size(self) -> None:
        if self._content_length() > MAX_BODY_BYTES:
            raise ApiError(413, "payload_too_large")

    def _require_core(self) -> OrionCore:
        core = self.server.core
        if core is None:
            raise ApiError(503, "core_not_available")
        return core

    def _content_length(self) -> int:
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        try:
            return int(raw)
        except ValueError:
            return MAX_BODY_BYTES + 1

    def _read_json_body(self) -> dict[str, Any]:
        if not self._content_length():
            return {}
        try:
            raw = self.rfile.read(self._content_length())
            parsed = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ApiError(400, "invalid_json") from error
        if not isinstance(parsed, dict):
            raise ApiError(400, "invalid_json", "body must be a JSON object")
        return parsed

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
