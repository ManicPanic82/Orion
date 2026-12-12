"""Orion Core service facade: lifecycle, health, events, and API wiring.

The Core now owns the composed Core services (see
:mod:`orion.core.services`): the resident agent, durable task manager,
permission gateway, model manager, experience recorder, and learning manager.
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from orion.agent.planner import MockPlanner
from orion.config.providers import ProviderConfigurationStore
from orion.core.api import SCHEMA_VERSION, OrionApiServer
from orion.core.event_archive import EventArchive
from orion.core.events import EventStream, OrionEvent
from orion.core.health import HealthCheck, HealthMonitor, HealthSnapshot, HealthStatus
from orion.core.lifecycle import CoreLifecycleState
from orion.core.services import CoreServices, build_default_services, register_mock_model_profile
from orion.models.llama_server import LlamaServerRuntime
from orion.tasks.manager import TaskOperationError
from orion.tasks.models import Task

if TYPE_CHECKING:  # pragma: no cover - typing only
    from orion.scheduler import Scheduler

__all__ = ["OrionCore", "OrionCoreStatus", "PermissionActionError"]


class OrionCoreStatus:
    """Snapshot of the Core service as observed by the facade."""

    def __init__(
        self,
        state: CoreLifecycleState,
        status: HealthStatus,
        api_listening: bool,
        version: str,
    ) -> None:
        self.state = state
        self.status = status
        self.api_listening = api_listening
        self.version = version

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "status": self.status.value,
            "api_listening": self.api_listening,
            "version": self.version,
        }


class PermissionActionError(RuntimeError):
    """A permission action was rejected by authoritative gateway state."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class OrionCore:
    """Independent Orion Core process facade.

    Owns the lifecycle state machine, health monitor, event stream, and the
    loopback API for the lifetime of the service. It owns no children in this
    phase, so there is nothing to clean up beyond the API listener.
    """

    def __init__(
        self,
        *,
        version: str = "0.1.0",
        token: str = "",
        host: str = "127.0.0.1",
        port: int = 0,
        services: CoreServices | None = None,
        event_archive: EventArchive | None = None,
        unsloth_model: str | None = None,
        unsloth_executable: str | None = None,
        unsloth_output_root: str | None = None,
    ) -> None:
        """Create the facade.

        ``event_archive`` is optional and defaults to ``None``: embedded/default
        Core keeps events in memory only. Standalone Core injects a durable
        archive; it is a notification record, never the authoritative state.
        """
        self.version = version
        self._health_monitor = HealthMonitor()
        self._health_monitor.register("process", self._process_check)
        self._event_archive = event_archive
        self._events = EventStream(archive=event_archive)
        self._services = (
            services
            if services is not None
            else build_default_services(
                provider_config=ProviderConfigurationStore().load(),
                # Opt-in local Unsloth training. Explicit caller configuration
                # (Workstation Settings) wins over the process environment.
                unsloth_model=unsloth_model or os.environ.get("ORION_UNSLOTH_MODEL", ""),
                unsloth_executable=(
                    unsloth_executable or os.environ.get("ORION_UNSLOTH_EXE") or None
                ),
                unsloth_output_root=(
                    unsloth_output_root or os.environ.get("ORION_UNSLOTH_OUTPUT_DIR") or None
                ),
            )
        )
        scheduler = getattr(self._services, "scheduler", None)
        if scheduler is not None:
            # Scheduler events belong to the Core stream, not a private one.
            scheduler.attach_events(self._events)
        # Keep the binding descriptor so a stopped Core can be restarted with
        # a fresh server: server_close() permanently releases the socket and a
        # reused instance crashes serve_forever with an invalid descriptor.
        self._api_address = (host, port)
        self._api_token = token
        self._api = OrionApiServer(self._api_address, token=token, core=self)
        self._state = CoreLifecycleState.STOPPED
        self._status = OrionCoreStatus(
            state=self._state,
            status=HealthStatus.OK,
            api_listening=False,
            version=version,
        )
        self._task_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="orion-task")
        self._task_workers_lock = threading.Lock()
        self._task_futures: set[Any] = set()

    @property
    def services(self) -> CoreServices:
        """The composed Core services (resident agent, tasks, permissions...)."""
        return self._services

    # -- lifecycle ---------------------------------------------------------

    @property
    def state(self) -> CoreLifecycleState:
        return self._state

    @property
    def status(self) -> OrionCoreStatus:
        return self._status

    @property
    def api(self) -> OrionApiServer:
        return self._api

    @property
    def events(self) -> EventStream:
        return self._events

    @property
    def scheduler(self) -> Scheduler | None:
        """The Core-owned trigger ticker, or ``None`` when not composed."""
        return getattr(self._services, "scheduler", None)

    @property
    def event_archive(self) -> EventArchive | None:
        """The injected durable event archive, or ``None`` in embedded mode."""
        return self._event_archive

    # -- health probes -----------------------------------------------------

    def _process_check(self) -> HealthCheck:
        """Report the actual lifecycle state rather than a constant ``ok``."""
        state = self._state.value
        status = (
            HealthStatus.FAILED if self._state is CoreLifecycleState.FAILED else HealthStatus.OK
        )
        return HealthCheck(name="process", status=status, detail=f"state={state}")

    def _agent_check(self) -> HealthCheck:
        services = self._services
        try:
            planner = getattr(services.agent, "planner", None)
            planner_name = type(planner).__name__
            is_mock = bool(getattr(planner, "is_mock", False))
            services.task_manager.list_tasks()
        except Exception as exc:
            return HealthCheck(
                name="agent",
                status=HealthStatus.FAILED,
                detail=f"probe failed: {type(exc).__name__}",
            )
        suffix = " (mock)" if is_mock else ""
        return HealthCheck(
            name="agent", status=HealthStatus.OK, detail=f"planner={planner_name}{suffix}"
        )

    def _tasks_check(self) -> HealthCheck:
        try:
            count = len(self._services.task_manager.list_tasks())
        except Exception as exc:
            return HealthCheck(
                name="tasks",
                status=HealthStatus.FAILED,
                detail=f"probe failed: {type(exc).__name__}",
            )
        return HealthCheck(name="tasks", status=HealthStatus.OK, detail=f"{count} durable tasks")

    def _permissions_check(self) -> HealthCheck:
        try:
            mode = self._services.permission_gateway.mode.value
            audit_count = len(self._services.permission_gateway.audit_trail())
        except Exception as exc:
            return HealthCheck(
                name="permissions",
                status=HealthStatus.FAILED,
                detail=f"probe failed: {type(exc).__name__}",
            )
        return HealthCheck(
            name="permissions", status=HealthStatus.OK, detail=f"mode={mode}, audit={audit_count}"
        )

    def _experience_check(self) -> HealthCheck:
        try:
            count = len(self._services.experience_recorder.list_experiences())
        except Exception as exc:
            return HealthCheck(
                name="experience",
                status=HealthStatus.FAILED,
                detail=f"probe failed: {type(exc).__name__}",
            )
        return HealthCheck(
            name="experience", status=HealthStatus.OK, detail=f"{count} recorded episodes"
        )

    @staticmethod
    def _model_server_check(runtime: LlamaServerRuntime) -> HealthCheck:
        """Report the managed llama.cpp server truthfully (probe, not assumption)."""
        status = runtime.status()
        healthy = runtime.health()
        detail = f"{status['state']} at {status['endpoint']}"
        if status["owned"] and status["pid"]:
            detail += f" (pid {status['pid']})"
        if status["adopted"]:
            detail += " (adopted external server)"
        if status["last_error"]:
            detail += f"; last error: {status['last_error']}"
        elif not healthy:
            detail += "; endpoint is not answering"
        return HealthCheck(
            name="model_server",
            status=HealthStatus.OK if healthy else HealthStatus.DEGRADED,
            detail=detail,
        )

    def start(self) -> OrionCoreStatus:
        """Start the Core: STARTING -> READY/DEGRADED/FAILED, then serve API."""
        if self._state is not CoreLifecycleState.STOPPED:
            raise RuntimeError(f"cannot start Orion Core from state {self._state.value}")

        self._state = CoreLifecycleState.STARTING
        self._status = OrionCoreStatus(
            state=self._state,
            status=HealthStatus.OK,
            api_listening=False,
            version=self.version,
        )

        services = self._services
        # Register the now-connected subsystem health checks so the snapshot
        # and API health endpoint report real state.
        self._health_monitor.register("agent", self._agent_check)
        self._health_monitor.register("tasks", self._tasks_check)
        self._health_monitor.register("permissions", self._permissions_check)
        self._health_monitor.register("experience", self._experience_check)
        # A configured llama.cpp server is owned by Core: start it before the
        # resident profile is loaded. A failed start keeps Core/API available
        # (DEGRADED through the model_server health check), never a fake success.
        llama_server = getattr(services, "llama_server", None)
        if llama_server is not None:
            # The runtime records the typed error in its status; the health
            # check below reports it without echoing unbounded log text.
            with suppress(Exception):
                llama_server.start()
        # Only a mock host may load the placeholder profile. A real host must
        # receive a validated real profile from its own configuration.
        model_startup_error: str | None = None
        if services.model_manager.is_mock:
            register_mock_model_profile(services.model_manager)
        elif services.configured_model_profile is not None and not services.model_manager.is_ready:
            try:
                services.model_manager.load_profile(services.configured_model_profile)
            except Exception as exc:
                # Keep Core/API available in DEGRADED mode, but never hide a
                # failed real-model startup behind a healthy-looking mock.
                model_startup_error = str(exc)
        with suppress(Exception):
            services.model_manager.discover_profiles()

        self._health_monitor.register("model", services.model_manager.host.health_check)
        if llama_server is not None:
            self._health_monitor.register(
                "model_server", lambda: self._model_server_check(llama_server)
            )
        scheduler = getattr(services, "scheduler", None)
        if scheduler is not None:
            # The ticker authorises due triggers through the workflow manager;
            # it never executes a capability. Health reports its real state.
            self._health_monitor.register("scheduler", scheduler.health_check)
            scheduler.start()
        active_profile = services.model_manager.active_profile
        planner = getattr(services.agent, "planner", None)
        self._publish(
            "core.started",
            {
                "version": self.version,
                "agent": "resident",
                "planner": type(planner).__name__,
                "planner_mock": bool(getattr(planner, "is_mock", False)),
                "model": (
                    "mock"
                    if services.model_manager.is_mock
                    else (
                        active_profile.profile_id_or_name
                        if active_profile is not None
                        else "unavailable"
                    )
                ),
                "model_backend": (
                    active_profile.base_model.backend if active_profile is not None else None
                ),
                "model_startup_error": model_startup_error,
            },
        )

        snapshot = self._health_monitor.snapshot(state=self._state)
        overall = self._health_monitor.overall(snapshot)
        self._state = (
            CoreLifecycleState.READY if overall is HealthStatus.OK else CoreLifecycleState.DEGRADED
        )

        if self._api.is_closed:
            self._api = OrionApiServer(self._api_address, token=self._api_token, core=self)
        self._api.set_health(
            {
                "status": overall.value,
                "checks": [
                    {"name": check.name, "status": check.status.value, "detail": check.detail}
                    for check in snapshot.checks
                ],
                "state": self._state.value,
            }
        )
        self._api.start()
        self._status = OrionCoreStatus(
            state=self._state,
            status=overall,
            api_listening=True,
            version=self.version,
        )
        return self.status

    def stop(self) -> OrionCoreStatus:
        """Stop the Core: STOPPING -> STOPPED, then shut the API down."""
        if self._state is CoreLifecycleState.STOPPED:
            return self.status

        self._state = CoreLifecycleState.STOPPING
        scheduler = getattr(self._services, "scheduler", None)
        if scheduler is not None:
            scheduler.stop()
        self._api.stop()
        # Drain queued task work before stopping the model server it may use,
        # so an approved task finishes recording its durable state.
        self._drain_task_workers()
        llama_server = getattr(self._services, "llama_server", None)
        if llama_server is not None:
            # Only stops a process Core started; an adopted server keeps running.
            llama_server.stop()
        self._state = CoreLifecycleState.STOPPED
        self._status = OrionCoreStatus(
            state=self._state,
            status=HealthStatus.OK,
            api_listening=False,
            version=self.version,
        )
        return self.status

    # -- queries ------------------------------------------------------------

    def health(self) -> HealthSnapshot:
        """Return the latest composed health snapshot."""
        return self._health_monitor.snapshot(state=self._state)

    def event_stream(self) -> EventStream:
        return self._events

    # -- authoritative snapshots and event resync --------------------------

    def mock_flags(self) -> dict[str, bool]:
        """Report which parts of the pipeline are deterministic/mock.

        This is the single source of truth used by both the health probes and
        every UI presentation of state, so a remote client cannot mistake a
        mock planner or mock model host for an operational assistant.
        """
        planner = getattr(self._services.agent, "planner", None)
        agent_mock = isinstance(planner, MockPlanner) or bool(getattr(planner, "is_mock", False))
        return {
            "agent": agent_mock,
            "model": bool(getattr(self._services.model_manager, "is_mock", False)),
        }

    def snapshot_payload(self) -> dict[str, Any]:
        """Authoritative state for a reconnecting client.

        The event cursor is read *before* the task ledger: any task change that
        lands after the cursor is replayable through :meth:`events_page`.
        """
        cursor = self._events.sequence
        flags = self.mock_flags()
        model_status = self._services.model_manager.status
        mock = flags["agent"] or flags["model"]
        planner = getattr(self._services.agent, "planner", None)
        model_driven = not mock and getattr(planner, "is_model_driven", False)
        agent_detail = "Wired to tasks and the permission gateway. " + (
            "Planning is deterministic rule-based; no model inference participates."
            if not model_driven
            else "Model-driven planning is active."
        )
        model_detail = (
            f"{model_status.state.value} — mock host (no real inference)"
            if flags["model"]
            else f"{model_status.state.value} — real host"
        )
        from orion.autonomy import policy_display

        policy = self._services.permission_gateway.autonomy_policy
        return {
            "schema_version": SCHEMA_VERSION,
            "state": self._state.value,
            "status": self._status.status.value,
            "version": self.version,
            "agent": {"mock": flags["agent"], "detail": agent_detail},
            "autonomy": self._services.permission_gateway.mode.value,
            "autonomy_policy": "" if policy is None else policy_display(policy),
            "model": {
                "mock": flags["model"],
                "state": model_status.state.value,
                "display_state": model_status.display_state or model_status.state.value,
                "ready": bool(self._services.model_manager.is_ready),
                "profile_id": model_status.active_profile_id,
                "backend": (
                    self._services.model_manager.active_profile.base_model.backend
                    if self._services.model_manager.active_profile is not None
                    else None
                ),
                "last_error": model_status.last_error,
                "detail": model_detail,
            },
            "tasks": self.objectives_payload(),
            "events": {"cursor": cursor, "latest_sequence": cursor},
        }

    def events_page(self, *, after: int = 0, limit: int = 50) -> dict[str, Any]:
        """Serialize a resync page of real Core events."""
        page = self._events.since(after=after, limit=limit)
        return {
            "schema_version": SCHEMA_VERSION,
            "events": [
                {
                    "event_id": event.event_id,
                    "sequence": event.sequence,
                    "type": event.type,
                    "payload": dict(event.payload),
                    "timestamp": event.timestamp.isoformat(),
                }
                for event in page.events
            ],
            "next_cursor": page.next_cursor,
            "latest_sequence": page.latest_sequence,
            "gap": page.gap,
        }

    # -- events -------------------------------------------------------------

    def publish(self, event_type: str, payload: dict[str, object]) -> OrionEvent:
        """Publish an event into the Core stream."""
        return self._events.publish(event_type, payload)

    def _publish(self, event_type: str, payload: dict[str, object]) -> OrionEvent:
        return self._events.publish(event_type, payload)

    # -- objectives ---------------------------------------------------------

    def submit_objective(self, request: str, *, request_id: str | None = None) -> Task:
        """Persist an objective immediately, then queue proposal generation."""
        task = self._services.agent.accept_objective(request, request_id=request_id)
        try:
            task = self.start_task(task.task_id)
        except TaskOperationError:
            task = self._services.task_manager.get_task(task.task_id)
        self._publish(
            "objective.submitted",
            {"task_id": task.task_id, "objective_id": task.objective_id, "request": request},
        )
        return task

    def accept_objective(self, request: str, *, request_id: str | None = None) -> Task:
        """Persist a new objective without planning or executing it inline."""
        task = self._services.agent.accept_objective(request, request_id=request_id)
        self._publish(
            "objective.submitted",
            {"task_id": task.task_id, "objective_id": task.objective_id},
        )
        return task

    def objective_tasks(self, objective_id: str) -> list[Task]:
        """Return all tasks recorded for an objective (or with that task id)."""
        return [
            task
            for task in self._services.task_manager.list_tasks()
            if objective_id in {task.objective_id, task.task_id}
        ]

    def run_task(self, task_id: str) -> Task:
        """Execute a task through the resident agent."""
        return self._services.agent.run_task(task_id)

    def start_task(self, task_id: str) -> Task:
        """Queue proposal generation or execution on a Core worker."""
        with self._task_workers_lock:
            task = self._services.task_manager.get_task(task_id)
            if task.state.value == "created":
                self._services.task_manager.begin_proposal(task_id)
                worker = self._services.agent.propose_claimed_task
            else:
                self._services.agent.claim_task(task_id)
                worker = self._services.agent.run_claimed_task
            self._publish_task_state("task.queued", task_id)
            try:
                future = self._task_workers.submit(worker, task_id)
            except Exception:
                # No worker accepted the claim, so it is safe to request and
                # confirm cancellation before any capability can start.
                self._services.agent.cancel_task(task_id)
                self._services.task_manager.finish_cancellation(task_id)
                raise
            self._task_futures.add(future)
        # Register outside the lock: a finished future runs its callback
        # synchronously, and the callback takes the same non-reentrant lock.
        # Workers mutate the authoritative task ledger off the GUI thread.
        # Publish a notification when each finishes so clients reload state
        # instead of polling for it.
        future.add_done_callback(
            lambda finished, claimed_id=task_id: self._on_task_future_done(finished, claimed_id)
        )
        return self._services.task_manager.get_task(task_id)

    def _on_task_future_done(self, future: Any, task_id: str) -> None:
        with self._task_workers_lock:
            self._task_futures.discard(future)
        self._publish_task_updated(task_id)

    def _drain_task_workers(self, timeout_s: float = 10.0) -> None:
        """Wait for queued task work so shutdown does not lose durable state."""
        if threading.current_thread().name.startswith("orion-task"):
            # A worker must never wait on the pool that is running it.
            return
        with self._task_workers_lock:
            pending = list(self._task_futures)
        if pending:
            wait(pending, timeout=timeout_s)

    def _publish_task_state(self, event_type: str, task_id: str) -> None:
        """Publish a task notification without making it authoritative."""
        with suppress(Exception):
            task = self._services.task_manager.get_task(task_id)
            self._publish(event_type, {"task_id": task.task_id, "state": task.state.value})

    def _publish_task_updated(self, task_id: str) -> None:
        # Notification failure must never turn a completed task into a failure.
        self._publish_task_state("task.updated", task_id)

    def approve_task(self, task_id: str, plan_hash: str) -> Task:
        """Approve the exact displayed plan and queue it for execution."""
        task = self._services.agent.approve_plan(task_id, plan_hash)
        self._publish_task_state("task.approved", task.task_id)
        return self.start_task(task.task_id)

    def reject_task(self, task_id: str) -> Task:
        task = self._services.agent.reject_plan(task_id)
        self._publish_task_state("task.rejected", task.task_id)
        return task

    def cancel_task(self, task_id: str) -> Task:
        """Cancel a task through the resident agent."""
        task = self._services.agent.cancel_task(task_id)
        self._publish_task_state("task.cancelled", task.task_id)
        return task

    def conversation_list_payload(self) -> list[dict[str, str]]:
        return [
            {
                "conversation_id": item.conversation_id,
                "title": item.title,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
            }
            for item in self._services.conversation_manager.list()
        ]

    def create_conversation(self, title: str = "New conversation") -> dict[str, str]:
        item = self._services.conversation_manager.create(title)
        return {
            "conversation_id": item.conversation_id,
            "title": item.title,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        }

    def conversation_payload(self, conversation_id: str) -> dict[str, Any]:
        item, messages = self._services.conversation_manager.get(conversation_id)
        return {
            "conversation": {
                "conversation_id": item.conversation_id,
                "title": item.title,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
            },
            "messages": [
                {
                    "message_id": message.message_id,
                    "role": message.role,
                    "content": message.content,
                    "created_at": message.created_at,
                    "status": message.status,
                }
                for message in messages
            ],
        }

    def stream_conversation_message(
        self, conversation_id: str, text: str, on_delta
    ) -> dict[str, str]:
        message = self._services.conversation_manager.respond(
            conversation_id, text, on_delta=on_delta
        )
        return {
            "message_id": message.message_id,
            "conversation_id": message.conversation_id,
            "status": message.status,
        }

    def cancel_conversation(self, conversation_id: str) -> bool:
        return self._services.conversation_manager.cancel(conversation_id)

    def resident_ai_status(self) -> dict[str, object]:
        return self._services.conversation_manager.model_status()

    # -- permission gateway ------------------------------------------------

    def permissions_state_payload(self) -> dict[str, Any]:
        from orion.autonomy import policy_display, policy_to_dict

        gateway = self._services.permission_gateway
        policy = gateway.autonomy_policy
        return {
            "mode": gateway.mode.value,
            "paused": bool(gateway.paused),
            "audit_count": len(gateway.audit_trail()),
            "policy": (
                None
                if policy is None
                else {
                    "level": policy.level.value,
                    "display": policy_display(policy),
                    **policy_to_dict(policy),
                }
            ),
        }

    def set_autonomy_policy(self, payload: dict[str, Any]) -> dict[str, Any]:
        from orion.autonomy import policy_from_dict

        policy = policy_from_dict(payload)
        gateway = self._services.permission_gateway
        gateway.set_autonomy_policy(policy)
        self._services.task_manager.set_autonomy_policy(gateway.autonomy_policy)
        return self.permissions_state_payload()

    def approvals_payload(self) -> list[dict[str, Any]]:
        return [
            approval.as_dict() for approval in self._services.permission_gateway.list_approvals()
        ]

    def grants_payload(self) -> list[dict[str, Any]]:
        return [grant.as_dict() for grant in self._services.permission_gateway.list_grants()]

    def audit_payload(self, limit: int = 50) -> list[dict[str, Any]]:
        records = self._services.permission_gateway.audit_trail()
        bounded = records[-limit:] if limit > 0 else []
        return [record.as_dict() for record in bounded]

    def _pending_approval(self, approval_id: str):
        from orion.permissions.models import ApprovalStatus

        gateway = self._services.permission_gateway
        try:
            approval = gateway.get_approval(approval_id)
        except KeyError as error:
            raise PermissionActionError(
                "approval_not_found", f"approval not found: {approval_id}"
            ) from error
        if approval.is_expired():
            raise PermissionActionError("approval_expired", "approval expired")
        if approval.status is not ApprovalStatus.PENDING:
            raise PermissionActionError(
                "approval_not_pending", f"approval is {approval.status.value}"
            )
        return approval

    def approve_permission(self, approval_id: str) -> dict[str, Any]:
        self._pending_approval(approval_id)
        return self._services.permission_gateway.approve(approval_id).as_dict()

    def deny_permission(self, approval_id: str) -> dict[str, Any]:
        self._pending_approval(approval_id)
        return self._services.permission_gateway.deny(approval_id).as_dict()

    def revoke_approval(self, approval_id: str) -> bool:
        return self._services.permission_gateway.revoke_approval(approval_id)

    def revoke_grant(self, grant_id: str) -> bool:
        return self._services.permission_gateway.revoke_grant(grant_id)

    # -- learning pipeline -------------------------------------------------

    def learning_state_payload(self) -> dict[str, Any]:
        manager = self._services.learning_manager
        state, detail = manager.trainer_status()
        return {
            "trainer_state": state,
            "detail": detail,
            "is_mock": manager.is_mock,
            "trainer_available": manager.trainer_available,
            "dataset_count": len(manager.list_datasets()),
            "run_count": len(manager.list_runs()),
        }

    def learning_experiences_payload(self) -> list[dict[str, Any]]:
        return [
            experience.as_dict(redact=True)
            for experience in self._services.experience_recorder.list_experiences()
        ]

    def learning_datasets_payload(self) -> list[dict[str, Any]]:
        return [
            dataset.as_manifest() for dataset in self._services.learning_manager.list_datasets()
        ]

    def learning_runs_payload(self) -> list[dict[str, Any]]:
        return [run.as_dict() for run in self._services.learning_manager.list_runs()]

    def learning_run_payload(self, run_id: str) -> dict[str, Any]:
        return self._services.learning_manager.refresh_run(run_id).as_dict()

    def cancel_learning_run(self, run_id: str) -> dict[str, Any]:
        return self._services.learning_manager.cancel_run(run_id).as_dict()

    def learning_evaluations_payload(self) -> list[dict[str, Any]]:
        return [item.as_dict() for item in self._services.learning_manager.list_evaluations()]

    def learning_promotions_payload(self) -> list[dict[str, Any]]:
        return [item.as_dict() for item in self._services.learning_manager.list_promotions()]

    # -- voice -------------------------------------------------------------

    @staticmethod
    def _voice_provider_payload(provider: Any) -> dict[str, Any] | None:
        if provider is None:
            return None
        return {
            "is_mock": bool(getattr(provider, "is_mock", False)),
            "is_available": getattr(provider, "is_available", None),
            "unavailable_reason": str(getattr(provider, "unavailable_reason", "") or ""),
            "last_error": str(getattr(provider, "last_error", "") or ""),
        }

    def voice_state_payload(self) -> dict[str, Any]:
        manager = self._services.voice_manager
        if manager is None:
            return {"available": False, "reason": "no voice manager is composed"}
        settings = manager.settings
        try:
            health = dict(manager.health())
        except Exception as error:  # noqa: BLE001 - health failure is reported, not hidden
            health = {}
            health_error = f"voice health could not be read: {type(error).__name__}"
        else:
            health_error = ""
        start = getattr(settings, "quiet_hours_start", None)
        end = getattr(settings, "quiet_hours_end", None)
        return {
            "available": True,
            "health": health,
            "health_error": health_error,
            "mic_enabled": bool(manager.mic_enabled),
            "listening": bool(manager.is_listening),
            "speaking": bool(manager.is_speaking),
            "last_error": str(manager.last_error or ""),
            "providers": {
                "stt": self._voice_provider_payload(manager.stt),
                "tts": self._voice_provider_payload(manager.tts),
            },
            "settings": {
                "push_to_talk_enabled": bool(settings.push_to_talk_enabled),
                "mic_enabled": bool(settings.mic_enabled),
                "tts_enabled": bool(settings.tts_enabled),
                "tts_voice": str(settings.tts_voice),
                "confirm_low_confidence": bool(settings.confirm_low_confidence),
                "confidence_threshold": float(settings.confidence_threshold),
                "quiet_hours_start": start.isoformat() if start is not None else None,
                "quiet_hours_end": end.isoformat() if end is not None else None,
            },
            "tts_voices": list(manager.available_tts_voices()),
        }

    def voice_push_to_talk_start(self) -> dict[str, Any]:
        manager = self._services.voice_manager
        if manager is None:
            return {"started": False, "last_error": "voice is not available"}
        started = bool(manager.push_to_talk_start())
        return {"started": started, "last_error": str(manager.last_error or "")}

    def voice_push_to_talk_stop(self) -> dict[str, Any]:
        manager = self._services.voice_manager
        if manager is None:
            return {"transcript": None, "last_error": "voice is not available"}
        transcript = manager.push_to_talk_stop()
        return {
            "transcript": transcript.as_dict() if transcript is not None else None,
            "last_error": str(manager.last_error or ""),
        }

    def voice_submit_transcription(self, payload: dict[str, Any]) -> dict[str, Any]:
        from orion.voice.models import Transcription

        manager = self._services.voice_manager
        if manager is None:
            return {"submitted": False, "last_error": "voice is not available"}
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("transcript text must be a non-empty string")
        confidence = payload.get("confidence", 1.0)
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise ValueError("transcript confidence must be a number")
        transcript = Transcription(
            text=text[:20_000],
            confidence=float(confidence),
            requires_confirmation=bool(payload.get("requires_confirmation", False)),
            language=str(payload.get("language", "en") or "en"),
        )
        submitted = bool(manager.submit_transcription(transcript))
        return {"submitted": submitted, "last_error": str(manager.last_error or "")}

    def voice_stop_speaking(self) -> dict[str, Any]:
        manager = self._services.voice_manager
        if manager is None:
            return {"stopped": False}
        manager.stop_speaking()
        return {"stopped": True}

    # -- delegation --------------------------------------------------------

    @staticmethod
    def _delegation_task_payload(task: Any) -> dict[str, Any]:
        """Safe task view: never include the handoff payload or permission context."""
        return {
            "task_id": str(getattr(task, "task_id", "")),
            "parent_task_id": getattr(task, "parent_task_id", None),
            "provider_task_id": str(getattr(task, "provider_task_id", "")),
            "status": str(
                getattr(getattr(task, "status", ""), "value", getattr(task, "status", ""))
            ),
            "created_at": str(getattr(task, "created_at", "")),
            "updated_at": str(getattr(task, "updated_at", "")),
            "result": dict(getattr(task, "result", {}) or {}),
            "artifacts": [str(item) for item in getattr(task, "artifacts", []) or []],
            "error": getattr(task, "error", None),
        }

    def delegation_state_payload(self) -> dict[str, Any]:
        manager = self._services.delegation_manager
        if manager is None:
            return {"available": False, "reason": "no delegation manager is composed"}
        provider = getattr(manager, "provider", None)
        try:
            health = bool(manager.health())
        except Exception as error:  # noqa: BLE001 - reported, never hidden
            health = False
            health_error = f"{type(error).__name__}: {error}"
        else:
            health_error = ""
        return {
            "available": True,
            "health": health,
            "health_error": health_error,
            "task_count": len(manager.list_tasks()),
            "provider": (
                None
                if provider is None
                else {
                    "kind": type(provider).__name__,
                    "is_mock": bool(getattr(provider, "is_mock", False)),
                    "is_available": getattr(provider, "is_available", None),
                    "unavailable_reason": str(getattr(provider, "unavailable_reason", "") or ""),
                    "last_error": str(getattr(provider, "last_error", "") or ""),
                }
            ),
        }

    def delegation_tasks_payload(self) -> list[dict[str, Any]]:
        manager = self._services.delegation_manager
        if manager is None:
            raise KeyError("delegation manager is not composed")
        return [self._delegation_task_payload(task) for task in manager.list_tasks()]

    def delegation_task_payload(self, task_id: str) -> dict[str, Any]:
        manager = self._services.delegation_manager
        if manager is None:
            raise KeyError("delegation manager is not composed")
        return self._delegation_task_payload(manager.progress(task_id))

    def cancel_delegation_task(self, task_id: str) -> dict[str, Any]:
        manager = self._services.delegation_manager
        if manager is None:
            raise KeyError("delegation manager is not composed")
        return self._delegation_task_payload(manager.cancel(task_id))

    def verify_delegation_task(self, task_id: str) -> dict[str, Any]:
        manager = self._services.delegation_manager
        if manager is None:
            raise KeyError("delegation manager is not composed")
        return {"verified": bool(manager.verify_result(task_id))}

    def submit_delegation(self, payload: dict[str, Any]) -> dict[str, Any]:
        from orion.delegation.models import DelegationPayload

        manager = self._services.delegation_manager
        if manager is None:
            raise KeyError("delegation manager is not composed")
        objective = payload.get("objective")
        if not isinstance(objective, str) or not objective.strip():
            raise ValueError("delegation objective must be a non-empty string")
        if len(objective) > 2_000:
            raise ValueError("delegation objective exceeds the allowed length")
        handoff = DelegationPayload(
            objective=objective,
            scope=str(payload.get("scope", "") or "")[:256],
            constraints=[str(item)[:256] for item in payload.get("constraints", [])][:32],
            allowed_workspace=str(payload.get("allowed_workspace", "") or "")[:1024],
            expected_artifacts=[str(item)[:256] for item in payload.get("expected_artifacts", [])][
                :32
            ],
            acceptance_criteria=[
                str(item)[:256] for item in payload.get("acceptance_criteria", [])
            ][:32],
            # A remote caller never supplies the permission context: the
            # external agent inherits Orion's gateway decision.
        )
        parent = payload.get("parent_task_id")
        approval = payload.get("approval_id")
        task = manager.submit(
            handoff,
            parent_task_id=str(parent) if isinstance(parent, str) and parent else None,
            approval_id=str(approval) if isinstance(approval, str) and approval else None,
        )
        return self._delegation_task_payload(task)

    # -- gaming ------------------------------------------------------------

    @staticmethod
    def _gaming_episode_payload(episode: Any) -> dict[str, Any]:
        """Safe episode view: no observation image data and no free-text notes."""
        observations = getattr(episode, "observations", ()) or ()
        actions = getattr(episode, "actions", ()) or ()
        return {
            "episode_id": str(getattr(episode, "episode_id", "")),
            "task_id": str(getattr(episode, "task_id", "")),
            "started_at": str(getattr(episode, "started_at", "")),
            "ended_at": getattr(episode, "ended_at", None),
            "reward": float(getattr(episode, "reward", 0.0) or 0.0),
            "success_metrics": dict(getattr(episode, "success_metrics", {}) or {}),
            "observation_count": len(observations),
            "action_count": len(actions),
        }

    def gaming_state_payload(self) -> dict[str, Any]:
        manager = self._services.gaming_manager
        if manager is None:
            return {"available": False, "reason": "no gaming manager is composed"}
        session = getattr(manager, "session", None)
        try:
            actions_allowed = bool(manager.is_action_allowed())
        except Exception:  # noqa: BLE001 - reported as unknown, never hidden
            actions_allowed = None
        delivered: Any = None
        if session is not None:
            getter = getattr(session, "delivered_actions", None)
            if callable(getter):
                try:
                    delivered = getter()
                except Exception:  # noqa: BLE001
                    delivered = None
        try:
            delivered_count = len(delivered) if delivered is not None else None
        except TypeError:
            delivered_count = None
        return {
            "available": True,
            "selected_window": str(getattr(manager, "selected_window", "") or ""),
            "foreground_window": getattr(manager, "foreground_window", None),
            "capture_state": str(
                getattr(getattr(manager, "capture_state", ""), "value", manager.capture_state)
            ),
            "actions_allowed": actions_allowed,
            "episode_count": len(manager.list_episodes()),
            "session": (
                None
                if session is None
                else {
                    "kind": type(session).__name__,
                    "is_mock": bool(getattr(session, "is_mock", False)),
                    "is_available": getattr(session, "is_available", None),
                    "unavailable_reason": str(getattr(session, "unavailable_reason", "") or ""),
                    "last_error": str(getattr(session, "last_error", "") or ""),
                    "delivered_action_count": delivered_count,
                }
            ),
        }

    def gaming_episodes_payload(self) -> list[dict[str, Any]]:
        manager = self._services.gaming_manager
        if manager is None:
            raise KeyError("gaming manager is not composed")
        return [self._gaming_episode_payload(episode) for episode in manager.list_episodes()]

    def gaming_episode_payload(self, episode_id: str) -> dict[str, Any]:
        manager = self._services.gaming_manager
        if manager is None:
            raise KeyError("gaming manager is not composed")
        return self._gaming_episode_payload(manager.get_episode(episode_id))

    def task_payload(self, task: Task) -> dict[str, Any]:
        """Serialize a task for API transport."""
        return {
            "task_id": task.task_id,
            "objective_id": task.objective_id,
            "title": task.title,
            "state": task.state.value,
            "started_at": task.started_at,
            "finished_at": task.finished_at,
            "result_summary": task.result_summary,
            "failure_code": task.failure_code,
            "cancellation_status": task.cancellation_status.value,
            "recovery_safe": task.recovery_safe,
            "request": task.request,
            "plan_hash": task.plan_hash,
            "approved_plan_hash": task.approved_plan_hash,
            "approval_status": task.approval_status,
            "progress": {
                "completed": sum(1 for step in task.steps if step.state.value == "completed"),
                "total": len(task.steps),
            },
            "steps": [
                {
                    "step_id": s.step_id,
                    "capability_id": s.capability_id,
                    "state": s.state.value,
                    "outcome": s.outcome,
                    "error": s.error,
                    "output": s.output,
                    "input": s.input,
                    "review_preview": s.review_preview,
                    "expected_outcome": s.expected_outcome,
                    "dependencies": s.dependencies,
                    "risk": s.risk,
                    "approval_required": s.approval_required,
                }
                for s in task.steps
            ],
        }

    def objectives_payload(self) -> list[dict[str, Any]]:
        """Serialize the snapshot's task window for API transport.

        The durable ledger is unbounded, so the snapshot carries only the most
        recent ``SNAPSHOT_TASK_LIMIT`` tasks plus every non-terminal task (which
        may still need approval, cancellation or inspection). Ordering stays
        chronological, matching the previous full-ledger payload.
        """
        return [
            self.task_payload(task) for task in self._services.task_manager.list_snapshot_tasks()
        ]

    def objective_tasks_payload(self, objective_id: str) -> list[dict[str, Any]]:
        return [self.task_payload(task) for task in self.objective_tasks(objective_id)]
