"""Tests for ModelManager lifecycle."""

from __future__ import annotations

import contextlib

from orion.models import (
    AdapterRequiredError,
    MockModelHost,
    ModelLoadError,
    ModelLoadState,
    ModelManager,
    ModelProfile,
    UnsupportedBackendError,
)


def test_valid_mock_profile_loads_and_generates() -> None:
    # The mock host is injected explicitly; ModelManager() never defaults to it.
    manager = ModelManager(host=MockModelHost())
    profile = ModelProfile(profile_id="mock", base_model="mock-base")
    manager.register(profile)
    loaded = manager.load_profile(profile)
    assert loaded.profile_id == "mock"
    assert manager.is_ready is True
    assert manager.state is ModelLoadState.READY
    assert "MOCK_RESPONSE" in manager.generate("hi")
    assert manager.status.is_mock is True


def test_missing_required_adapter_fails() -> None:
    manager = ModelManager()
    profile = ModelProfile(profile_id="req", base_model="mock-base", adapter_requirement="required")
    try:
        manager.load_profile(profile)
    except AdapterRequiredError:
        pass
    else:
        raise AssertionError("expected failure")
    assert manager.state is ModelLoadState.FAILED
    assert manager.active_profile is None


def test_incompatible_backend_fails() -> None:
    manager = ModelManager()
    profile = ModelProfile(profile_id="bad", base_model="x", backend="nonexistent")
    # backend stored on base_model
    profile.base_model.backend = "nonexistent"
    try:
        manager.load_profile(profile)
    except UnsupportedBackendError:
        pass
    else:
        raise AssertionError("expected failure")


def test_partial_load_cleans_up() -> None:
    from orion.models import MockModelHost

    host = MockModelHost(fail_health=True)
    manager = ModelManager(host=host)
    profile = ModelProfile(profile_id="h", base_model="mock-base")
    with contextlib.suppress(Exception):
        manager.load_profile(profile)
    assert manager.state is ModelLoadState.FAILED
    assert host.loaded_profile is None
    assert host.state is ModelLoadState.UNLOADED


def test_profile_switching() -> None:
    manager = ModelManager(host=MockModelHost())
    p1 = ModelProfile(profile_id="p1", base_model="mock-base")
    p2 = ModelProfile(profile_id="p2", base_model="mock-base")
    manager.load_profile(p1)
    assert manager.active_profile_id == "p1"
    manager.load_profile(p2)
    assert manager.active_profile_id == "p2"
    manager.unload()
    assert manager.state is ModelLoadState.UNLOADED
    assert manager.active_profile is None


def test_health_failure_prevents_ready() -> None:
    from orion.models import MockModelHost

    host = MockModelHost(fail_health=True)
    manager = ModelManager(host=host)
    profile = ModelProfile(profile_id="hf", base_model="mock-base")
    with contextlib.suppress(Exception):
        manager.load_profile(profile)
    assert manager.state is not ModelLoadState.READY


def test_default_manager_is_fail_closed_and_not_mock() -> None:
    from orion.models.host_standby import StandbyModelHost

    manager = ModelManager()

    assert isinstance(manager.host, StandbyModelHost)
    assert manager.is_mock is False
    assert manager.status.is_mock is False
    try:
        manager.load_profile(ModelProfile(profile_id="x", base_model="x"))
    except ModelLoadError:
        pass
    else:
        raise AssertionError("a default ModelManager must not load a model")

# -- honest display state --------------------------------------------------


class _BusyHost(MockModelHost):
    @property
    def is_busy(self) -> bool:
        return True


class _DisconnectedHost(MockModelHost):
    def describe_runtime(self):
        description = super().describe_runtime()
        description.details["connection"] = "disconnected"
        return description


class _RecoverableHost(MockModelHost):
    def __init__(self) -> None:
        super().__init__()
        self.recover_calls = 0

    def recover(self) -> bool:
        self.recover_calls += 1
        return True


def test_display_state_reports_busy_while_generating() -> None:
    manager = ModelManager(host=_BusyHost())
    manager.load_profile(ModelProfile(profile_id="busy", base_model="mock-base"))
    assert manager.display_state == "busy"
    assert manager.status.display_state == "busy"
    assert manager.status.as_dict()["display_state"] == "busy"


def test_display_state_reports_unavailable_not_ready() -> None:
    manager = ModelManager(host=_DisconnectedHost())
    manager.load_profile(ModelProfile(profile_id="gone", base_model="mock-base"))
    assert manager.is_ready is True
    # A loaded profile whose endpoint is disconnected is never shown as ready.
    assert manager.display_state == "unavailable"


def test_display_state_reports_failure_and_unloaded() -> None:
    assert ModelManager().display_state == "unloaded"
    failed = ModelManager(host=MockModelHost(fail_health=True))
    with contextlib.suppress(Exception):
        failed.load_profile(ModelProfile(profile_id="f", base_model="mock-base"))
    assert failed.display_state == "failed"


def test_recover_is_bounded_and_reports_its_result() -> None:
    host = _RecoverableHost()
    manager = ModelManager(host=host)
    manager.load_profile(ModelProfile(profile_id="r", base_model="mock-base"))
    assert manager.recover() is True
    assert host.recover_calls == 1
    assert manager.display_state == "ready"
    assert manager.status.last_error is None



def test_route_and_load_uses_runtime_candidate_and_loads_selected_profile() -> None:
    from orion.models import ModelCandidate, RoutingRequest

    manager = ModelManager(host=MockModelHost())
    small = ModelProfile(profile_id="small", base_model="mock-base")
    large = ModelProfile(profile_id="large", base_model="mock-base")
    manager.register(small)
    manager.register(large)
    decision = manager.route_and_load(
        RoutingRequest("general", 100, 100),
        [
            ModelCandidate("large", frozenset({"general"}), 4096, 3000),
            ModelCandidate("small", frozenset({"general"}), 4096, 1000),
        ],
    )
    assert decision.selected_profile_id == "small"
    assert manager.active_profile_id == "small"
    assert manager.last_routing_decision is decision


def test_route_and_load_does_not_bypass_resource_constraints_for_override() -> None:
    from orion.models import ModelCandidate, RoutingRequest

    manager = ModelManager(host=MockModelHost())
    profile = ModelProfile(profile_id="too-large", base_model="mock-base")
    manager.register(profile)
    decision = manager.route_and_load(
        RoutingRequest("general", 100, 100, available_vram_mb=2048, reserved_vram_mb=512),
        [ModelCandidate("too-large", frozenset({"general"}), 4096, 4096)],
        preferred_profile_id="too-large",
    )
    assert not decision.is_routable
    assert manager.active_profile is None
    assert "VRAM" in decision.rejected["too-large"][0]


def test_generate_for_task_routes_before_inference() -> None:
    from orion.models import ModelCandidate, RoutingRequest

    manager = ModelManager(host=MockModelHost())
    profile = ModelProfile(profile_id="task-model", base_model="mock-base")
    manager.register(profile)
    response = manager.generate_for_task(
        "hello",
        RoutingRequest("general", 10, 10),
        [ModelCandidate("task-model", frozenset({"general"}), 4096)],
    )
    assert "MOCK_RESPONSE" in response
    assert manager.active_profile_id == "task-model"


def test_generate_for_task_fails_closed_when_no_candidate_is_eligible() -> None:
    from orion.models import ModelCandidate, ModelLoadError, RoutingRequest

    manager = ModelManager(host=MockModelHost())
    manager.register(ModelProfile(profile_id="undersized", base_model="mock-base"))
    try:
        manager.generate_for_task(
            "hello",
            RoutingRequest("general", 1000, 1000),
            [ModelCandidate("undersized", frozenset({"general"}), 128)],
        )
    except ModelLoadError as exc:
        assert "no model can serve task" in str(exc)
    else:
        raise AssertionError("routing must fail closed")
    assert manager.active_profile is None



def test_route_and_load_does_not_reload_the_already_active_profile() -> None:
    class CountingHost(MockModelHost):
        def __init__(self) -> None:
            super().__init__()
            self.load_count = 0

        def load(self, profile) -> None:
            self.load_count += 1
            super().load(profile)

    from orion.models import ModelCandidate, RoutingRequest

    host = CountingHost()
    manager = ModelManager(host=host)
    profile = ModelProfile(profile_id="already-active", base_model="mock-base")
    manager.register(profile)
    manager.load_profile(profile)
    assert host.load_count == 1

    decision = manager.route_and_load(
        RoutingRequest("general", 100, 100),
        [ModelCandidate("already-active", frozenset({"general"}), 4096)],
    )

    assert decision.selected_profile_id == "already-active"
    assert manager.active_profile_id == "already-active"
    assert host.load_count == 1
