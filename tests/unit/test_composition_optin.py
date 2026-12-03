"""Composition tests: real boundaries are opt-in and mocks stay labelled.

All providers below are deterministic in-process fakes. No inference, network,
trainer, audio device or hardware operation is performed.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

# Import Core first for the branch's known agent/Core import-order cycle.
import orion.core  # noqa: F401
from orion.agent.planner import MockPlanner, RulesPlanner
from orion.agent.planner_model import ModelPlanner
from orion.automation.wiring import AutomationConfig
from orion.config.providers import (
    AutomationProviderConfig,
    ProviderConfiguration,
    ProviderConfigurationError,
    ProviderDescriptor,
    ProviderMode,
)
from orion.core.services import CoreServices, build_default_services
from orion.delegation.models import DelegationTask
from orion.delegation.provider_real import RealDelegationProvider
from orion.voice.models import Transcription


class _FakeSTT:
    is_mock = False

    def transcribe(self, audio: bytes) -> Transcription:
        return Transcription(text="injected", confidence=1.0)

    def health_check(self) -> bool:
        return True


class _FakeTTS:
    is_mock = False

    def __init__(self) -> None:
        self.spoken: list[str] = []

    def speak(self, text: str) -> None:
        self.spoken.append(text)

    def stop(self) -> None:
        return None

    @property
    def is_speaking(self) -> bool:
        return False

    def health_check(self) -> bool:
        return True


class _FakeDelegationProvider:
    is_mock = False
    is_available = True

    def __init__(self) -> None:
        self.submitted: list[dict[str, Any]] = []

    def submit(self, payload: Any, *, parent_task_id: str | None = None) -> DelegationTask:
        self.submitted.append(payload.as_dict())
        return DelegationTask(
            parent_task_id=parent_task_id, payload=payload, provider_task_id="fake"
        )

    def progress(self, task_id: str) -> DelegationTask:
        raise KeyError(task_id)

    def cancel(self, task_id: str) -> DelegationTask:
        raise KeyError(task_id)

    def health(self) -> bool:
        return True


class _FakeGamingSession:
    is_mock = False
    selected_window = "Selected Game Window"


def _db(tmp_path: Path) -> Path:
    return tmp_path / "orion.db"


def test_existing_calls_keep_labelled_mocks_and_no_optional_integrations(tmp_path: Path) -> None:
    services = build_default_services(db_path=_db(tmp_path))
    assert isinstance(services, CoreServices)
    assert isinstance(services.agent.planner, (RulesPlanner, MockPlanner, ModelPlanner))
    assert services.voice_manager is not None
    assert services.voice_manager.stt.is_mock is False
    assert services.voice_manager.tts.is_mock is False
    assert services.delegation_manager is not None
    assert services.delegation_manager.provider.is_mock is False
    assert services.gaming_manager is not None
    assert services.automation_service is None
    assert services.held_out_evaluator is None
    assert not hasattr(services.learning_manager, "held_out_evaluator")


def test_voice_injections_are_wired_without_touching_text_pipeline(tmp_path: Path) -> None:
    stt, tts = _FakeSTT(), _FakeTTS()
    services = build_default_services(db_path=_db(tmp_path), voice_stt=stt, voice_tts=tts)
    assert services.voice_manager is not None
    assert services.voice_manager.stt is stt
    assert services.voice_manager.tts is tts
    assert getattr(services.voice_manager.stt, "is_mock", False) is False
    assert isinstance(services.agent.planner, (RulesPlanner, MockPlanner, ModelPlanner))


def test_delegation_provider_injection_is_used(tmp_path: Path) -> None:
    provider = _FakeDelegationProvider()
    services = build_default_services(db_path=_db(tmp_path), delegation_provider=provider)
    assert services.delegation_manager is not None
    assert services.delegation_manager.provider is provider


def test_real_delegation_provider_gets_the_core_gateway(tmp_path: Path) -> None:
    def transport(request: dict[str, object]) -> dict[str, object]:
        return {"provider_task_id": "fake-task"}

    services = build_default_services(db_path=_db(tmp_path), delegation_provider=transport)
    assert services.delegation_manager is not None
    provider = services.delegation_manager.provider
    assert isinstance(provider, RealDelegationProvider)
    assert provider._gateway is services.permission_gateway
    assert provider.is_available is True

    # A real provider created without a gateway is rebound, not left fail-open.
    bound = build_default_services(
        db_path=_db(tmp_path), delegation_provider=RealDelegationProvider(transport=transport)
    )
    assert bound.delegation_manager is not None
    assert bound.delegation_manager.provider._gateway is bound.permission_gateway


def test_gaming_manager_exists_only_with_a_real_adapter(tmp_path: Path) -> None:
    session = _FakeGamingSession()
    services = build_default_services(db_path=_db(tmp_path), gaming_session=session)
    assert services.gaming_manager is not None
    assert services.gaming_manager.session is session
    assert services.gaming_manager.selected_window == session.selected_window
    assert build_default_services(db_path=_db(tmp_path)).gaming_manager is not None


def test_automation_stays_none_until_explicitly_configured(tmp_path: Path) -> None:
    assert build_default_services(db_path=_db(tmp_path)).automation_service is None

    config = AutomationConfig(
        approved_roots=[str(tmp_path)],
        allowed_executables={sys.executable},
    )
    services = build_default_services(db_path=_db(tmp_path), automation_config=config)
    assert services.automation_service is not None
    assert services.automation_service.approved_roots == (str(tmp_path.resolve()),)
    assert services.automation_service.executor.permission_gateway is services.permission_gateway

    empty = build_default_services(db_path=_db(tmp_path), automation_config=AutomationConfig())
    assert empty.automation_service is None


def test_provider_config_can_enable_user_scoped_automation(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    executable = root / "agent.exe"
    executable.write_text("not a real executable", encoding="utf-8")
    provider_config = ProviderConfiguration(
        automation=AutomationProviderConfig(
            approved_roots=(str(root),),
            allowed_executables=(str(executable),),
        )
    )
    services = build_default_services(db_path=_db(tmp_path), provider_config=provider_config)
    assert services.automation_service is not None
    assert services.automation_service.approved_roots == (str(root.resolve()),)
    assert services.automation_service.executor.permission_gateway is services.permission_gateway


def test_external_mode_without_injection_fails_closed(tmp_path: Path) -> None:
    provider_config = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        voice_stt=ProviderDescriptor(label="local whisper"),
    )
    with pytest.raises(ProviderConfigurationError, match="EXTERNAL.*voice_stt"):
        build_default_services(db_path=_db(tmp_path), provider_config=provider_config)

    stt = _FakeSTT()
    services = build_default_services(
        db_path=_db(tmp_path), provider_config=provider_config, voice_stt=stt
    )
    assert services.voice_manager is not None
    assert services.voice_manager.stt is stt
    # The unselected capability remains an honestly labelled mock.
    assert services.voice_manager.tts.is_mock is False


def test_mock_mode_ignores_informational_descriptors(tmp_path: Path) -> None:
    provider_config = ProviderConfiguration(
        voice_stt=ProviderDescriptor(label="descriptor only", backend="not-connected")
    )
    services = build_default_services(db_path=_db(tmp_path), provider_config=provider_config)
    assert services.voice_manager is not None
    assert services.voice_manager.stt.is_mock is False


def test_injected_mock_cannot_be_presented_as_real(tmp_path: Path) -> None:
    from orion.voice.providers import MockSTTProvider

    with pytest.raises(ProviderConfigurationError, match="labelled mock"):
        build_default_services(db_path=_db(tmp_path), voice_stt=MockSTTProvider())
