"""Orion Core service facade behaviour."""

from __future__ import annotations

from orion.core.composition import build_runtime_routing_provider
from orion.core.health import HealthStatus
from orion.core.lifecycle import CoreLifecycleState
from orion.core.service import OrionCore, OrionCoreStatus
from orion.core.services import build_default_services
from orion.models.host import MockModelHost, RuntimeDescription
from orion.models.profile import ModelProfile


def test_core_starts_into_ready_state_and_serves_the_api(tmp_path) -> None:
    # Inject clean mock services so the lifecycle contract is tested against a
    # known offline/mock configuration rather than a machine's persisted
    # provider config (which may select an unreachable external model host).
    services = build_default_services(db_path=tmp_path / "orion.db")
    core = OrionCore(version="0.1.0", token="token", host="127.0.0.1", port=0, services=services)

    status = core.start()

    assert isinstance(status, OrionCoreStatus)
    assert core.state is CoreLifecycleState.READY
    assert status.state is CoreLifecycleState.READY
    assert status.status is HealthStatus.OK
    assert status.api_listening is True
    assert status.version == "0.1.0"
    assert core.api.listening is True


def test_core_started_event_reports_the_composed_model_and_planner(tmp_path) -> None:
    core = OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    received = []
    core.events.subscribe(received.append)

    core.start()
    try:
        started = next(event for event in received if event.type == "core.started")
        assert started.payload["model"] == "unavailable"
        assert started.payload["planner"] == "RulesPlanner"
        assert started.payload["planner_mock"] is False
        assert started.payload["model_startup_error"] is None

        snapshot = core.snapshot_payload()
        assert snapshot["model"]["profile_id"] is None
        assert snapshot["model"]["backend"] is None
    finally:
        core.stop()


def test_core_keeps_api_available_and_reports_real_model_startup_failure(tmp_path) -> None:
    class FailingRealHost(MockModelHost):
        @property
        def is_mock(self) -> bool:
            return False

        def describe_runtime(self) -> RuntimeDescription:
            return RuntimeDescription(backend="ollama", mock=False)

        def load(self, profile: ModelProfile) -> None:
            raise RuntimeError("local endpoint is unavailable")

    services = build_default_services(
        db_path=tmp_path / "orion.db",
        model_host=FailingRealHost(),
    )
    services.configured_model_profile = ModelProfile(
        profile_id="resident-ollama",
        base_model="offline-model",
        backend="ollama",
    )
    core = OrionCore(services=services)
    received = []
    core.events.subscribe(received.append)

    status = core.start()
    try:
        assert status.state is CoreLifecycleState.DEGRADED
        assert status.api_listening is True
        started = next(event for event in received if event.type == "core.started")
        assert started.payload["model"] == "unavailable"
        assert "local endpoint is unavailable" in started.payload["model_startup_error"]
        snapshot = core.snapshot_payload()
        assert snapshot["model"]["ready"] is False
        assert "local endpoint is unavailable" in snapshot["model"]["last_error"]
    finally:
        core.stop()


def test_core_health_snapshot_reflects_the_running_state(tmp_path) -> None:
    # Use an isolated mock configuration for a deterministic readiness contract.
    core = OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    core.start()

    snapshot = core.health()

    assert snapshot.state is CoreLifecycleState.READY
    assert snapshot.ok is True
    names = {check.name for check in snapshot.checks}
    assert "process" in names
    # Service checks are registered at start; sorted order starts with "agent".
    assert snapshot.checks[0].name == "agent"


def test_core_without_model_does_not_report_full_readiness(tmp_path) -> None:
    """A real host that cannot load a profile must report DEGRADED, never READY.

    This locks in the honest lifecycle contract discovered during the audit:
    a Core with no operational model must not present full operational
    readiness, even though its loopback API stays available.
    """

    class UnloadedRealHost(MockModelHost):
        @property
        def is_mock(self) -> bool:
            return False

        def describe_runtime(self) -> RuntimeDescription:
            return RuntimeDescription(backend="ollama", mock=False)

    services = build_default_services(db_path=tmp_path / "orion.db", model_host=UnloadedRealHost())
    services.configured_model_profile = ModelProfile(
        profile_id="resident-ollama", base_model="offline-model", backend="ollama"
    )
    core = OrionCore(services=services)

    # No profile was loaded (no call to load_profile), so there is no ready model.
    assert core.services.model_manager.is_ready is False
    status = core.start()
    try:
        assert status.state is CoreLifecycleState.DEGRADED
        assert status.api_listening is True  # API remains available in DEGRADED mode
        snapshot = core.health()
        assert snapshot.state is CoreLifecycleState.DEGRADED
        assert snapshot.ok is False
        model_check = next(check for check in snapshot.checks if check.name == "model")
        assert model_check.status is HealthStatus.FAILED
    finally:
        core.stop()


def test_core_stop_returns_to_stopped_state() -> None:
    core = OrionCore()
    core.start()
    status = core.stop()

    assert core.state is CoreLifecycleState.STOPPED
    assert status.state is CoreLifecycleState.STOPPED
    assert status.api_listening is False
    assert core.api.listening is False


def test_core_restarts_after_stop_without_stale_api_socket(tmp_path) -> None:
    """A stopped Core must be able to start again.

    Regression: server_close() permanently releases the listening socket, so
    reusing the old OrionApiServer crashed serve_forever in a background thread
    (Invalid file descriptor: -1) and start() raised "did not enter serve loop".
    """
    import threading

    core = OrionCore(services=build_default_services(db_path=tmp_path / "orion.db"))
    baseline_threads = threading.active_count()
    first_port = None
    for _cycle in range(5):
        status = core.start()
        assert status.state is CoreLifecycleState.READY
        assert status.api_listening is True
        assert core.api.listening is True
        if first_port is None:
            first_port = core.api.port
        core.stop()
        assert core.state is CoreLifecycleState.STOPPED
        assert core.api.listening is False
        # No worker or API threads accumulate across restart cycles.
        assert threading.active_count() <= baseline_threads + 1
    # The server instance is replaced on each start, never a closed socket.
    assert core.api.is_closed is True


def test_core_cannot_start_twice() -> None:
    core = OrionCore()

    core.start()
    try:
        core.start()
        raise AssertionError("expected a RuntimeError when starting twice")
    except RuntimeError as error:
        assert "cannot start Orion Core" in str(error)
    finally:
        core.stop()


def test_core_publishes_events_into_its_stream() -> None:
    core = OrionCore()
    received = []
    core.events.subscribe(received.append)

    core.publish("task.created", {"task_id": "t1"})

    assert len(received) == 1
    assert received[0].type == "task.created"
    assert core.events.sequence == 1


def test_core_starts_and_stops_a_managed_llama_server(tmp_path) -> None:
    services = build_default_services(db_path=tmp_path / "orion.db")

    class _Runtime:
        def __init__(self) -> None:
            self.started = 0
            self.stopped = 0

        def start(self) -> dict[str, object]:
            self.started += 1
            return {"state": "running"}

        def stop(self) -> dict[str, object]:
            self.stopped += 1
            return {"state": "stopped"}

        def status(self) -> dict[str, object]:
            return {
                "state": "running",
                "pid": 1,
                "endpoint": "http://127.0.0.1:8093/v1",
                "owned": True,
                "adopted": False,
                "last_error": None,
            }

        def health(self) -> bool:
            return True

    runtime = _Runtime()
    services.llama_server = runtime  # type: ignore[assignment]
    core = OrionCore(token="token", host="127.0.0.1", port=0, services=services)

    core.start()
    try:
        assert runtime.started == 1
        snapshot = core.health()
        check = next(item for item in snapshot.checks if item.name == "model_server")
        assert check.status is HealthStatus.OK
        assert "8093" in check.detail
    finally:
        core.stop()

    assert runtime.stopped == 1


def test_snapshot_task_window_is_bounded_but_keeps_active_tasks(tmp_path) -> None:
    """The unbounded durable ledger must not make every snapshot O(history)."""
    from orion.tasks.manager import SNAPSHOT_TASK_LIMIT
    from orion.tasks.models import Task, TaskState

    services = build_default_services(db_path=tmp_path / "orion.db")
    core = OrionCore(services=services)
    repository = services.task_manager._repository

    for index in range(SNAPSHOT_TASK_LIMIT + 10):
        repository.save(
            Task(
                task_id=f"task-{index:04d}",
                title=f"task {index}",
                state=TaskState.COMPLETED,
                created_at=f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}",
            )
        )
    repository.save(
        Task(
            task_id="task-active",
            title="still waiting for approval",
            state=TaskState.AWAITING_APPROVAL,
            created_at="2025-12-31T00:00:00",
        )
    )

    ids = [item["task_id"] for item in core.objectives_payload()]

    # Recent window plus the old task that is still actionable.
    assert len(ids) == SNAPSHOT_TASK_LIMIT + 1
    assert ids[0] == "task-active"
    assert ids[-1] == f"task-{SNAPSHOT_TASK_LIMIT + 9:04d}"
    # The oldest completed tasks fall outside the window.
    assert "task-0000" not in ids
    assert "task-0009" not in ids
    # Chronological order is preserved for the window that is returned.
    assert ids[1:] == sorted(ids[1:])



def test_core_accepts_explicit_memory_embedding_provider(tmp_path) -> None:
    class LocalEmbedder:
        name = "test-local-embedder"
        dimension = 3

        def embed(self, text: str) -> tuple[float, ...]:
            return (1.0, 0.0, 0.0)

    embedder = LocalEmbedder()
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        memory_embedder=embedder,
    )

    assert services.memory_manager.embedder is embedder
    assert services.memory_manager.embedding_status["provider"] == "test-local-embedder"


def test_core_defaults_to_offline_memory_embedding_provider(tmp_path) -> None:
    from orion.memory.embeddings import HashedNgramEmbedder

    services = build_default_services(db_path=tmp_path / "orion.db")

    assert isinstance(services.memory_manager.embedder, HashedNgramEmbedder)



def test_runtime_routing_provider_uses_only_fresh_per_gpu_telemetry() -> None:
    from datetime import UTC, datetime, timedelta

    from orion.hardware.manager import HardwareManager
    from orion.hardware.models import GPUInfo, TelemetrySnapshot, Vendor
    from orion.models.host import MockModelHost
    from orion.models.manager import ModelManager
    from orion.models.profile import ModelProfile

    model_manager = ModelManager(host=MockModelHost())
    profile = ModelProfile(
        profile_id="gpu-profile",
        base_model="mock",
        metadata={
            "routing": {
                "supported_tasks": ["general"],
                "device": "gpu",
                "gpu_uuid": "GPU-test",
                "estimated_vram_mb": 1800,
                "estimated_latency_ms": 80,
                "quality_score": 0.8,
                "benchmark_id": "test-benchmark",
                "benchmark_measured_at": datetime.now(UTC).isoformat(),
                "benchmark_max_age_days": 30,
            }
        },
    )
    model_manager.register(profile)
    model_manager.load_profile(profile)

    hardware = HardwareManager()
    now = datetime.now(UTC)
    hardware.record_telemetry(
        TelemetrySnapshot(
            timestamp=now.isoformat(),
            gpu=GPUInfo(name="Test GPU", vendor=Vendor.NVIDIA, device_id="GPU-test"),
            vram_used_mb=1000,
            vram_total_mb=4000,
        )
    )
    hardware.record_telemetry(
        TelemetrySnapshot(
            timestamp=(now - timedelta(seconds=90)).isoformat(),
            gpu=GPUInfo(name="Stale GPU", vendor=Vendor.NVIDIA, device_id="GPU-stale"),
            vram_used_mb=0,
            vram_total_mb=24000,
        )
    )

    request, candidates = build_runtime_routing_provider(model_manager, hardware)(500, 256)

    assert request.available_vram_by_device == {"GPU-test": 3000}
    assert len(candidates) == 1
    assert candidates[0].device_id == "GPU-test"
    assert candidates[0].estimated_vram_mb == 1800



def test_runtime_routing_provider_refreshes_stale_gpu_telemetry_on_demand() -> None:
    from datetime import UTC, datetime

    from orion.hardware.models import GPUInfo, TelemetrySnapshot, Vendor
    from orion.models.host import MockModelHost
    from orion.models.manager import ModelManager
    from orion.models.profile import ModelProfile

    model_manager = ModelManager(host=MockModelHost())
    profile = ModelProfile(
        profile_id="gpu-profile",
        base_model="mock",
        metadata={
            "routing": {
                "supported_tasks": ["general"],
                "device": "gpu",
                "gpu_uuid": "GPU-refreshed",
                "estimated_vram_mb": 1800,
                "estimated_latency_ms": 80,
                "quality_score": 0.8,
                "benchmark_id": "test-benchmark",
                "benchmark_measured_at": datetime.now(UTC).isoformat(),
                "benchmark_max_age_days": 30,
            }
        },
    )
    model_manager.register(profile)
    model_manager.load_profile(profile)

    class RefreshingHardware:
        def __init__(self) -> None:
            self.snapshots = []
            self.refresh_calls = 0

        def get_telemetry(self):
            return list(self.snapshots)

        def request_telemetry_refresh(self):
            self.refresh_calls += 1
            self.snapshots = [
                TelemetrySnapshot(
                    timestamp=datetime.now(UTC).isoformat(),
                    gpu=GPUInfo(
                        name="Refreshed GPU",
                        vendor=Vendor.NVIDIA,
                        device_id="GPU-refreshed",
                    ),
                    vram_used_mb=1200,
                    vram_total_mb=4000,
                )
            ]
            return list(self.snapshots)

    hardware = RefreshingHardware()
    result = build_runtime_routing_provider(model_manager, hardware)(500, 256)

    assert result is not None
    request, candidates = result
    assert hardware.refresh_calls == 1
    assert request.available_vram_by_device == {"GPU-refreshed": 2800}
    assert len(candidates) == 1
    assert candidates[0].device_id == "GPU-refreshed"


def test_runtime_routing_provider_ignores_profiles_without_explicit_metadata() -> None:
    from orion.hardware.manager import HardwareManager
    from orion.models.host import MockModelHost
    from orion.models.manager import ModelManager
    from orion.models.profile import ModelProfile

    model_manager = ModelManager(host=MockModelHost())
    profile = ModelProfile(profile_id="unconfigured", base_model="mock")
    model_manager.register(profile)
    model_manager.load_profile(profile)

    assert build_runtime_routing_provider(model_manager, HardwareManager())(100, 100) is None
