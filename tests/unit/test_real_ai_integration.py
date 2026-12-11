"""Core composition must inject real AI integrations only when configured."""

from __future__ import annotations

from pathlib import Path

from orion.agent.planner import RulesPlanner
from orion.agent.planner_model import ModelPlanner
from orion.core.services import build_default_services
from orion.learning.connector_real import RealTrainerConnector


class _FakeHost:
    """Minimal non-mock host for composition tests (no inference performed)."""

    is_mock = False

    def describe_runtime(self):
        from orion.models.host import RuntimeDescription

        return RuntimeDescription(backend="fake", available=True)

    def supports_backend(self, backend):
        return backend == "fake"

    def load(self, profile):
        return None

    def unload(self):
        return None

    def generate(self, prompt, **_kwargs):
        return '{"steps": []}'

    def cancel_generation(self):
        return None

    def health_check(self):
        from orion.core.health import HealthCheck, HealthStatus

        return HealthCheck(name="model", status=HealthStatus.OK, detail="fake")

    def runtime_info(self):
        return {}

    @property
    def loaded_profile(self):
        return None

    @property
    def state(self):
        from orion.models.state import ModelLoadState

        return ModelLoadState.UNLOADED


def test_default_composition_has_no_implicit_mock_trainer(tmp_path: Path) -> None:
    services = build_default_services(db_path=tmp_path / "orion.db")
    assert isinstance(services.agent.planner, RulesPlanner)
    assert services.learning_manager.connector is None
    assert services.learning_manager.is_mock is False
    assert services.learning_manager.trainer_available is False
    assert services.held_out_evaluator is None


def test_real_host_drives_model_planner(tmp_path: Path) -> None:
    host = _FakeHost()
    services = build_default_services(db_path=tmp_path / "orion.db", model_host=host)
    assert isinstance(services.agent.planner, ModelPlanner)
    assert services.agent.planner.is_mock is False
    assert services.model_manager.host is host


def test_real_trainer_transport_and_evaluator_are_injected(tmp_path: Path) -> None:
    def _transport(request, *, timeout_s, cancel_event):
        return {}

    services = build_default_services(
        db_path=tmp_path / "orion.db",
        trainer_transport=_transport,
        evaluation_fn=lambda example, expected: {
            "example_id": example["id"],
            "predicted": expected,
        },
    )
    assert isinstance(services.learning_manager.connector, RealTrainerConnector)
    assert services.learning_manager.is_mock is False
    assert services.held_out_evaluator is not None
    assert services.held_out_evaluator.is_available is True
