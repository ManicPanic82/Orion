"""Qt-free tests for the Voice, Delegation and Gaming view models.

Every status assertion is about state read from an injected manager/provider or
about an explicitly unavailable state. No test accepts invented transcripts,
spoken text, health results or real capture on a mock adapter.
"""

from __future__ import annotations

from types import SimpleNamespace

from orion.delegation import DelegationTask
from orion.delegation.provider import MockDelegationProvider
from orion.ui.viewmodels.delegation_vm import DelegationViewModel
from orion.ui.viewmodels.gaming_vm import GamingViewModel
from orion.ui.viewmodels.voice_vm import VoiceViewModel


def _services(**services: object) -> SimpleNamespace:
    """A duck-typed CoreServices stand-in passed directly to a view model."""
    return SimpleNamespace(**services)


def _voice_manager(
    *,
    is_mock: bool,
    available: bool = True,
    healthy: bool = True,
    reason: str = "",
    with_providers: bool = True,
) -> SimpleNamespace:
    def provider() -> SimpleNamespace:
        return SimpleNamespace(
            is_mock=is_mock,
            is_available=available,
            unavailable_reason=reason,
            last_error=None,
            health_check=lambda: healthy,
        )

    return SimpleNamespace(
        stt=provider() if with_providers else None,
        tts=provider() if with_providers else None,
        health=lambda: {
            "stt": healthy,
            "tts": healthy,
            "mic_enabled": True,
        },
        mic_enabled=True,
        is_listening=True,
        is_speaking=False,
        last_error=None,
        settings=SimpleNamespace(
            mic_enabled=True,
            tts_enabled=True,
            push_to_talk_enabled=True,
            confirm_low_confidence=True,
            confidence_threshold=0.8,
            quiet_hours_start=None,
            quiet_hours_end=None,
        ),
    )


# -- voice -----------------------------------------------------------------


def test_voice_vm_without_services_is_unavailable() -> None:
    snapshot = VoiceViewModel(None).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "No Core services are connected" in snapshot.reason
    assert snapshot.rows == ()
    assert snapshot.providers == ()
    assert VoiceViewModel(None).is_connected is False


def test_voice_vm_without_voice_manager_names_the_missing_service() -> None:
    snapshot = VoiceViewModel(_services(task_manager=object())).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "do not expose a voice manager" in snapshot.reason


def test_voice_vm_labels_mock_providers_and_shows_real_settings() -> None:
    manager = _voice_manager(is_mock=True)
    vm = VoiceViewModel(_services(voice_manager=manager))

    assert vm.is_connected is True
    snapshot = vm.snapshot()
    assert snapshot.status == "MOCK"
    assert "labelled MOCK" in snapshot.reason
    assert [row.state for row in snapshot.providers] == ["MOCK", "MOCK"]

    rows = "\n".join(row.display() for row in snapshot.rows)
    assert "Mic enabled: yes" in rows
    assert "Listening: yes" in rows
    assert "Speaking: no" in rows
    assert "Push-to-talk: yes" in rows
    assert "Confidence threshold: 0.8" in rows
    assert "Quiet hours: not configured" in rows
    assert "mock transcript" not in rows  # no invented transcript text


def test_voice_vm_operational_only_for_available_real_providers() -> None:
    snapshot = VoiceViewModel(_services(voice=_voice_manager(is_mock=False))).snapshot()

    assert snapshot.status == "OPERATIONAL"
    assert snapshot.reason == ""
    assert [row.state for row in snapshot.providers] == ["OPERATIONAL", "OPERATIONAL"]


def test_voice_vm_reports_missing_and_unavailable_providers() -> None:
    missing = VoiceViewModel(
        _services(voice_manager=_voice_manager(is_mock=True, with_providers=False))
    ).snapshot()
    assert missing.status == "UNAVAILABLE"
    assert "STT provider is not configured" in missing.reason
    assert "TTS provider is not configured" in missing.reason

    unavailable = VoiceViewModel(
        _services(
            voice_manager=_voice_manager(
                is_mock=False, available=False, healthy=False, reason="no local whisper module"
            )
        )
    ).snapshot()
    assert unavailable.status == "UNAVAILABLE"
    assert "no local whisper module" in unavailable.reason
    assert all(row.state == "UNAVAILABLE" for row in unavailable.providers)


def test_voice_vm_health_failure_is_reported_not_crashed() -> None:
    manager = _voice_manager(is_mock=False)
    manager.health = lambda: (_ for _ in ()).throw(RuntimeError("health probe failed"))

    snapshot = VoiceViewModel(_services(voice_manager=manager)).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "health probe failed" in snapshot.reason
    assert snapshot.providers == ()


def test_voice_vm_bounds_long_provider_reasons() -> None:
    manager = _voice_manager(is_mock=False, available=False, reason="x" * 500)

    snapshot = VoiceViewModel(_services(voice_manager=manager)).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert all(len(row.display()) < 260 for row in snapshot.providers)


# -- delegation ------------------------------------------------------------


def _delegation_manager(provider: object, tasks: object = ()) -> SimpleNamespace:
    return SimpleNamespace(
        provider=provider,
        list_tasks=lambda: list(tasks) if tasks is not None else [],
        health=lambda: True,
    )


def test_delegation_vm_without_services_is_unavailable() -> None:
    snapshot = DelegationViewModel(None).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "No Core services are connected" in snapshot.reason
    assert snapshot.tasks == ()
    assert DelegationViewModel(None).is_connected is False


def test_delegation_vm_without_manager_or_provider_is_unavailable() -> None:
    assert (
        "do not expose a delegation manager"
        in DelegationViewModel(_services(task_manager=object())).snapshot().reason
    )

    manager = SimpleNamespace(provider=None, list_tasks=lambda: [], health=lambda: True)
    snapshot = DelegationViewModel(_services(delegation_manager=manager)).snapshot()
    assert snapshot.status == "UNAVAILABLE"
    assert "No delegation provider is configured" in snapshot.reason


def test_delegation_vm_labels_mock_provider_and_bounds_task_rows() -> None:
    task = SimpleNamespace(
        task_id="abcdefgh-1234-5678",
        parent_task_id="parent-abcdefgh",
        provider_task_id="mock-1",
        status="completed",
        error=None,
        result={
            "summary": "mock completed",
            "api_token": "super-secret-value",
            "objective": "private prompt text",
            "extra": "y" * 300,
        },
        artifacts=["artifact-one.py", "artifact-two.py"],
    )
    vm = DelegationViewModel(
        _services(delegation_manager=_delegation_manager(MockDelegationProvider(), [task]))
    )

    assert vm.is_connected is True
    snapshot = vm.snapshot()
    assert snapshot.status == "MOCK"
    assert "labelled MOCK" in snapshot.reason
    assert len(snapshot.tasks) == 1
    row = snapshot.tasks[0].display()
    assert "status=completed" in row
    assert "parent=parent-a" in row
    assert "provider_task=mock-1" in row
    assert "artifact-one.py" in row
    assert "api_token=<redacted>" in row
    assert "super-secret-value" not in row
    assert "private prompt text" not in row
    assert len(row) < 500


def test_delegation_vm_reads_real_task_models_and_real_provider_fake() -> None:
    task = DelegationTask(
        parent_task_id="parent-1",
        provider_task_id="main-agent-7",
        artifacts=["verified.py"],
        error="handoff failed",
    )
    provider = SimpleNamespace(
        is_mock=False, is_available=True, health=lambda: True, unavailable_reason=""
    )
    snapshot = DelegationViewModel(
        _services(delegation=_delegation_manager(provider, [task]))
    ).snapshot()

    assert snapshot.status == "OPERATIONAL"
    assert snapshot.reason == ""
    row = snapshot.tasks[0].display()
    assert "status=submitted" in row
    assert "parent=parent-1" in row
    assert "error=handoff failed" in row
    assert "verified.py" in row


def test_delegation_vm_reports_unavailable_provider_and_read_failures() -> None:
    provider = SimpleNamespace(
        is_mock=False,
        is_available=False,
        health=lambda: False,
        unavailable_reason="no delegation transport configured",
    )
    snapshot = DelegationViewModel(
        _services(delegation_manager=_delegation_manager(provider))
    ).snapshot()
    assert snapshot.status == "UNAVAILABLE"
    assert "no delegation transport configured" in snapshot.reason

    healthy = SimpleNamespace(is_mock=False, is_available=True, health=lambda: True)
    manager = _delegation_manager(healthy)
    manager.list_tasks = lambda: (_ for _ in ()).throw(RuntimeError("task store locked"))
    failed = DelegationViewModel(_services(delegation_manager=manager)).snapshot()
    assert failed.status == "UNAVAILABLE"
    assert "task store locked" in failed.reason
    assert failed.tasks == ()


def test_delegation_vm_without_health_check_fails_closed() -> None:
    provider = SimpleNamespace(is_mock=False, is_available=True)
    snapshot = DelegationViewModel(
        _services(delegation_manager=_delegation_manager(provider))
    ).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "does not expose a health check" in snapshot.reason


def test_delegation_vm_mock_provider_with_empty_tasks_is_still_mock() -> None:
    snapshot = DelegationViewModel(
        _services(delegation_manager=_delegation_manager(MockDelegationProvider()))
    ).snapshot()

    assert snapshot.status == "MOCK"
    assert snapshot.tasks == ()


# -- gaming ----------------------------------------------------------------


def _gaming_manager(
    *, selected: str = "Game Window", capture: str = "active", foreground: str = "Game Window"
) -> SimpleNamespace:
    return SimpleNamespace(
        selected_window=selected,
        foreground_window=foreground,
        capture_state=capture,
        is_action_allowed=lambda: True,
        list_episodes=lambda: [],
    )


def _real_session(*, selected: str = "Game Window", available: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        selected_window=selected,
        capture_state="active",
        is_mock=False,
        is_available=available,
        unavailable_reason="" if available else "no OS capture adapter configured",
        delivered_actions=lambda: [object(), object()],
    )


def test_gaming_vm_without_services_or_manager_is_unavailable() -> None:
    assert "No Core services are connected" in GamingViewModel(None).snapshot().reason
    assert GamingViewModel(None).is_connected is False

    snapshot = GamingViewModel(_services(task_manager=object())).snapshot()
    assert snapshot.status == "UNAVAILABLE"
    assert "do not expose a gaming manager" in snapshot.reason


def test_gaming_vm_manager_alone_never_claims_active_capture() -> None:
    snapshot = GamingViewModel(_services(gaming_manager=_gaming_manager())).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "No real gaming session adapter is configured" in snapshot.reason
    assert any("not verified by a real adapter" in row.display() for row in snapshot.rows)


def test_gaming_vm_without_selected_window_is_unavailable() -> None:
    session = _real_session(selected="")
    snapshot = GamingViewModel(None, session).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "No game window is selected" in snapshot.reason


def test_gaming_vm_mock_session_is_not_real_capture() -> None:
    session = _real_session()
    session.is_mock = True
    snapshot = GamingViewModel(_services(gaming_manager=_gaming_manager()), session).snapshot()

    assert snapshot.status == "UNAVAILABLE"
    assert "MOCK gaming session" in snapshot.reason
    assert any("MOCK (not a real adapter)" in row.display() for row in snapshot.rows)


def test_gaming_vm_real_session_reports_scope_episodes_and_no_image_data() -> None:
    episode = SimpleNamespace(
        episode_id="episode-abcdefgh",
        reward=2.5,
        observations=[object(), object()],
        actions=[object()],
        success_metrics={"score": 7, "api_token": "secret-token"},
    )
    manager = _gaming_manager()
    manager.list_episodes = lambda: [episode]
    manager.foreground_window = "Another Window"
    session = _real_session()
    vm = GamingViewModel(_services(gaming_manager=manager), session)

    assert vm.is_connected is True
    snapshot = vm.snapshot()
    assert snapshot.status == "OPERATIONAL"
    assert snapshot.reason == ""

    rows = "\n".join(row.display() for row in snapshot.rows)
    assert "Capture state: active" in rows
    assert "Selected window: Game Window" in rows
    assert "foreground differs from the selected window" in rows
    assert "Delivered actions: 2" in rows
    assert len(snapshot.episodes) == 1
    episode_row = snapshot.episodes[0].display()
    assert "reward=2.5" in episode_row
    assert "observations=2" in episode_row
    assert "success=score=7" in episode_row
    assert "secret-token" not in episode_row
    assert "image_data" not in episode_row


def test_gaming_vm_unavailable_adapter_and_episode_failure_are_explicit() -> None:
    session = _real_session(available=False)
    snapshot = GamingViewModel(_services(gaming_manager=_gaming_manager()), session).snapshot()
    assert snapshot.status == "UNAVAILABLE"
    assert "no OS capture adapter configured" in snapshot.reason

    manager = _gaming_manager()
    manager.list_episodes = lambda: (_ for _ in ()).throw(RuntimeError("episode store locked"))
    failed = GamingViewModel(_services(gaming_manager=manager), _real_session()).snapshot()
    assert failed.status == "UNAVAILABLE"
    assert "episode store locked" in failed.reason
    assert failed.episodes == ()
