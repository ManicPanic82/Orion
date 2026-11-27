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

HEALTH_PATH = "/health"
SNAPSHOT_PATH = "/snapshot"
EVENTS_PATH = "/events"
OBJECTIVES_PATH = "/objectives"
ALLOWED_PATHS: frozenset[str] = frozenset(
    {
        HEALTH_PATH,
        SNAPSHOT_PATH,
        EVENTS_PATH,
        OBJECTIVES_PATH,
        "/objectives/{id}/tasks",
        "/objectives/{id}/run",
        "/objectives/{id}/cancel",
    }
)

_OBJECTIVE_TASKS_RE = re.compile(r"/objectives/([^/]+)/tasks")
_OBJECTIVE_RUN_RE = re.compile(r"/objectives/([^/]+)/run")
_OBJECTIVE_CANCEL_RE = re.compile(r"/objectives/([^/]+)/cancel")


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
        self._idempotency: OrderedDict[str, _IdempotencyEntry] = OrderedDict()
        self._idempotency_lock = threading.Lock()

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

    def set_health(self, payload: dict[str, Any]) -> None:
        """Publish the latest health payload to every connected client."""
        self._health = payload

    def start(self) -> None:
        """Serve requests in a background thread until :meth:`stop`."""
        self._listening = True
        self._thread = threading.Thread(
            target=self.serve_forever, name="orion-core-api", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop serving, drain in-flight requests and release the socket.

        ``shutdown()`` only stops the serve loop; without ``server_close()`` the
        listening socket stays bound until garbage collection. That leaks a
        loopback port per Core start/stop and, on Windows, causes later
        ephemeral-port reuses to accept then abort connections.
        """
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
            path == OBJECTIVES_PATH
            or _OBJECTIVE_RUN_RE.fullmatch(path) is not None
            or _OBJECTIVE_CANCEL_RE.fullmatch(path) is not None
        )
        if not allowed:
            self._send_json(404, {"error": "not_found"})
            return
        try:
            self._require_auth()
            self._require_size()
            core = self._require_core()
            body = self._read_json_body()
            if path == OBJECTIVES_PATH:
                self._submit_objective(core, body)
                return
            match = _OBJECTIVE_RUN_RE.fullmatch(path) or _OBJECTIVE_CANCEL_RE.fullmatch(path)
            assert match is not None
            action = "run" if _OBJECTIVE_RUN_RE.fullmatch(path) else "cancel"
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
        task = core.submit_objective(request, request_id=request_id)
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
        task = core.run_task(task_id) if action == "run" else core.cancel_task(task_id)
        payload = core.task_payload(task)
        self.server.remember_result(key, fingerprint, 200, payload)
        self._send_json(200, payload)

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
