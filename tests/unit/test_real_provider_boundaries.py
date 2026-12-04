"""Boundary tests for real-provider adapters.

Every adapter must fail clearly when its dependency is absent, and must work
end-to-end when an explicit fake is injected through its contract. No optional
ML/provider library is installed in this environment, so these tests exercise
boundaries only; they do not claim real hardware or provider support.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

# Import Core first: this branch has a pre-existing import-order cycle between
# orion.core and orion.models, which is outside this real-provider stream.
import orion.core  # noqa: F401
from orion.delegation import (
    DelegationManager,
    DelegationPayload,
    DelegationPermissionError,
    DelegationStatus,
    DelegationTransportError,
    DelegationUnavailableError,
    RealDelegationProvider,
)
from orion.gaming import (
    ActionType,
    CapturedFrame,
    GamingAction,
    GamingActionError,
    GamingSessionError,
    GamingUnavailableError,
    RealWindowSession,
    WindowScopeError,
)
from orion.models import (
    AdapterRequiredError,
    BackendCapabilityError,
    BackendCapabilityProbe,
    BackendUnavailableError,
    ModelLoadError,
    ModelLoadState,
    ModelManager,
    ModelProfile,
    PartialLoadError,
    RealLocalModelHost,
    UnsupportedBackendError,
)
from orion.permissions import AutonomyMode, PermissionGateway, PermissionGrant
from orion.voice import (
    AudioRetention,
    MicState,
    RealSTTProvider,
    RealTTSProvider,
    Transcription,
    VoiceManager,
    VoiceProviderCallError,
    VoiceProviderError,
    VoiceProviderUnavailableError,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = str(REPO_ROOT)


# -- no import-time third-party dependencies ------------------------------


def test_real_adapters_do_not_import_optional_libraries_at_import_time() -> None:
    code = (
        "import sys;"
        "import orion.core;"  # pre-existing core/models import-order cycle in this branch
        "import orion.models.host_real, orion.voice.providers_real, "
        "orion.delegation.provider_real, orion.gaming.adapters_real;"
        "assert not {'torch', 'whisper', 'faster_whisper', 'numpy', 'pyttsx3', "
        "'mss', 'win32gui'} & set(sys.modules);"
        "print('ok')"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


# -- model host -----------------------------------------------------------


def _available_probe() -> BackendCapabilityProbe:
    return BackendCapabilityProbe(
        backend="llama.cpp",
        device="cpu",
        available=True,
        supports_adapters=True,
        supports_quantisation=("none", "4bit"),
        reason="injected test evidence",
    )


def _profile(**kwargs: object) -> ModelProfile:
    values: dict[str, object] = {
        "profile_id": "real-profile",
        "base_model": "llama.cpp",
        "backend": "llama.cpp",
    }
    values.update(kwargs)
    return ModelProfile(**values)


def _host_with_fake_backend() -> tuple[RealLocalModelHost, list, list, list]:
    loaded: list = []
    generated: list = []
    unloaded: list = []

    def load_fn(profile: ModelProfile) -> object:
        handle = object()
        loaded.append((profile, handle))
        return handle

    def generate_fn(handle: object, prompt: str, max_tokens: int | None, event) -> str:
        generated.append((handle, prompt, max_tokens, event))
        return "real backend output"

    def unload_fn(handle: object) -> None:
        unloaded.append(handle)

    host = RealLocalModelHost(
        probe=_available_probe,
        load_fn=load_fn,
        generate_fn=generate_fn,
        unload_fn=unload_fn,
        health_fn=lambda handle: True,
    )
    return host, loaded, generated, unloaded


def test_model_host_default_is_unavailable_and_fails_clearly() -> None:
    host = RealLocalModelHost()
    runtime = host.describe_runtime()
    assert host.is_available is False
    assert runtime.available is False
    assert runtime.mock is False
    assert runtime.supports_backend("mock") is False
    assert runtime.supports_backend("llama.cpp") is False
    assert "torch" in runtime.details["module_presence"]
    assert runtime.details["gtx_980_maxwell_validation"] == "unvalidated"

    with pytest.raises(BackendUnavailableError) as exc:
        host.load(_profile())
    assert exc.value.error_code == "backend_unavailable"
    assert host.state is ModelLoadState.UNLOADED
    assert host.health_check().status.value == "failed"
    assert host.runtime_info()["is_available"] is False


def test_model_host_broken_probe_fails_closed() -> None:
    def broken() -> BackendCapabilityProbe:
        raise RuntimeError("probe crashed")

    host = RealLocalModelHost(probe=broken)
    assert host.is_available is False
    assert "probe failed" in host.capability.reason
    assert "RuntimeError" in host.capability.reason


def test_model_host_rejects_mock_unsupported_and_missing_adapter() -> None:
    host, _, _, _ = _host_with_fake_backend()
    with pytest.raises(UnsupportedBackendError):
        host.load(ModelProfile(profile_id="m", base_model="mock"))
    with pytest.raises(UnsupportedBackendError):
        host.load(ModelProfile(profile_id="x", base_model="other", backend="other"))
    with pytest.raises(AdapterRequiredError):
        host.load(_profile(adapter_requirement="required"))


def test_model_host_rejects_unsupported_adapter_capability() -> None:
    probe = BackendCapabilityProbe(
        backend="llama.cpp", available=True, supports_adapters=False, reason="test"
    )
    host = RealLocalModelHost(probe=lambda: probe, load_fn=lambda profile: object())
    with pytest.raises(BackendCapabilityError):
        host.load(_profile(adapter_requirement="required", adapter_path="adapter.bin"))


def test_model_host_no_load_callable_never_publishes_ready() -> None:
    host = RealLocalModelHost(probe=_available_probe)
    with pytest.raises(BackendCapabilityError):
        host.load(_profile())
    assert host.state is not ModelLoadState.READY


def test_model_host_load_failure_is_typed_and_not_ready() -> None:
    def failing_load(profile: ModelProfile) -> object:
        raise RuntimeError("backend exploded")

    host = RealLocalModelHost(probe=_available_probe, load_fn=failing_load)
    with pytest.raises(PartialLoadError):
        host.load(_profile())
    assert host.state is ModelLoadState.FAILED
    assert host.loaded_profile is None


def test_model_host_injected_backend_runs_with_real_state() -> None:
    host, loaded, generated, unloaded = _host_with_fake_backend()
    profile = _profile()
    host.load(profile)
    assert host.state is ModelLoadState.READY
    assert host.loaded_profile is profile
    assert host.health_check().status.value == "ok"
    assert host.generate("hello", max_tokens=8) == "real backend output"
    assert generated[0][1:3] == ("hello", 8)
    assert loaded[0][0] is profile
    host.unload()
    assert host.state is ModelLoadState.UNLOADED
    assert len(unloaded) == 1
    assert host.health_check().status.value == "failed"


def test_model_host_honours_cancellation() -> None:
    host, _, _, _ = _host_with_fake_backend()
    host.load(_profile())
    event = threading.Event()
    event.set()
    with pytest.raises(ModelLoadError):
        host.generate("hello", cancel_event=event)


def test_model_manager_accepts_real_host_behind_existing_protocol() -> None:
    host, _, _, _ = _host_with_fake_backend()
    manager = ModelManager(host=host)
    manager.load(_profile())
    assert manager.is_ready is True
    assert manager.is_mock is False
    manager.unload()
    assert manager.is_ready is False


# -- voice ----------------------------------------------------------------


def test_voice_unavailable_defaults_fail_clearly() -> None:
    import unittest.mock as mock

    # Patch importlib.util.find_spec to control module availability
    # ensuring tests are not dependent on system packages being installed
    with mock.patch(
        "importlib.util.find_spec",
        side_effect=lambda x: None if x in ("whisper", "pyttsx3") else None,
    ):
        stt = RealSTTProvider()
        tts = RealTTSProvider()
        assert stt.is_available is False
        assert tts.is_available is False
        assert "whisper" in stt.missing_modules
        assert "pyttsx3" in tts.missing_modules
        assert stt.mic_state is MicState.DISABLED
        with pytest.raises(VoiceProviderUnavailableError) as exc:
            stt.transcribe(b"audio")
        assert exc.value.error_code == "voice_provider_unavailable"
        with pytest.raises(VoiceProviderUnavailableError):
            tts.speak("hello")
        assert stt.health_check() is False
        assert tts.health_check() is False


def test_voice_capture_is_off_until_explicitly_started() -> None:
    stt = RealSTTProvider(
        transcribe_fn=lambda audio: Transcription(text=audio.decode()),
        availability_probe=lambda: True,
    )
    assert stt.capture_audio(b"hidden") is False
    assert stt.start_capture() is False  # microphone is disabled by default
    stt.enable_mic()
    assert stt.start_capture() is True
    assert stt.mic_state is MicState.LISTENING
    assert stt.capture_audio(b"hello") is True
    transcript = stt.stop_capture_and_transcribe()
    assert transcript is not None
    assert transcript.text == "hello"
    assert stt.mic_state is MicState.IDLE
    assert stt.capture_audio(b"after") is False
    stt.disable_mic()
    assert stt.mic_state is MicState.DISABLED


def test_voice_refuses_unimplemented_persistent_audio_retention() -> None:
    with pytest.raises(VoiceProviderError):
        RealSTTProvider(
            transcribe_fn=lambda audio: Transcription(),
            availability_probe=lambda: True,
            audio_retention=AudioRetention.PERSISTENT,
        )


def test_voice_provider_failure_is_isolated_from_text_path() -> None:
    received: list[str] = []

    def bad_transcribe(audio: bytes) -> Transcription:
        raise RuntimeError("stt engine failed")

    def bad_speak(text: str, event: threading.Event) -> None:
        raise RuntimeError("tts engine failed")

    stt = RealSTTProvider(transcribe_fn=bad_transcribe, availability_probe=lambda: True)
    tts = RealTTSProvider(speak_fn=bad_speak, availability_probe=lambda: True)
    manager = VoiceManager(stt=stt, tts=tts, message_callback=received.append)

    with pytest.raises(VoiceProviderCallError):
        stt.transcribe(b"audio")
    assert stt.mic_state is MicState.ERROR
    with pytest.raises(VoiceProviderCallError):
        tts.speak("hello")
    assert tts.is_speaking is False
    assert manager.submit_transcription(Transcription(text="typed text")) is True
    assert received == ["typed text"]


def test_real_tts_interrupt_stops_injected_speaker_immediately() -> None:
    started = threading.Event()
    finished: list[str] = []
    stopped: list[str] = []

    def speak(text: str, event: threading.Event) -> None:
        started.set()
        event.wait(timeout=1)
        finished.append("stopped" if event.is_set() else "not-stopped")

    def stop() -> None:
        stopped.append("stop-called")

    tts = RealTTSProvider(speak_fn=speak, stop_fn=stop, availability_probe=lambda: True)
    worker = threading.Thread(target=tts.speak, args=("hello",))
    worker.start()
    assert started.wait(timeout=1)
    tts.stop()
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert finished == ["stopped"]
    assert stopped == ["stop-called"]
    assert tts.is_speaking is False


def test_real_voice_providers_work_behind_existing_manager_contract() -> None:
    received: list[str] = []
    spoken: list[str] = []
    stt = RealSTTProvider(
        transcribe_fn=lambda audio: Transcription(text=audio.decode()),
        availability_probe=lambda: True,
    )
    tts = RealTTSProvider(
        speak_fn=lambda text, event: spoken.append(text),
        stop_fn=lambda: None,
        health_fn=lambda: True,
        availability_probe=lambda: True,
    )
    manager = VoiceManager(stt=stt, tts=tts, message_callback=received.append)
    assert manager.push_to_talk_start() is True
    manager.capture_audio(b"voice command")
    transcript = manager.push_to_talk_stop()
    assert transcript is not None
    assert manager.submit_transcription(transcript) is True
    assert received == ["voice command"]
    assert manager.speak("response") is True
    assert spoken == ["response"]
    manager.stop_speaking()
    assert manager.tts_state.value == "interrupted"
    assert manager.health() == {"stt": True, "tts": True, "mic_enabled": True}


# -- delegation -----------------------------------------------------------


def _gateway(action: str = "submit") -> PermissionGateway:
    gateway = PermissionGateway(mode=AutonomyMode.INDEPENDENT)
    gateway.add_grant(
        PermissionGrant(
            capability_id="delegation.external_transfer",
            action=action,
            resource=WORKSPACE,
            scope="repo",
        )
    )
    return gateway


def _payload() -> DelegationPayload:
    return DelegationPayload(
        objective="review patch",
        scope="repo",
        allowed_workspace=WORKSPACE,
        expected_artifacts=["patch.diff"],
        acceptance_criteria=["tests pass"],
        permission_context={"secret": "do-not-forward"},
    )


def _provider(
    gateway: PermissionGateway | None = None,
    transport=None,
    verifier=None,
) -> tuple[RealDelegationProvider, list]:
    calls: list = []

    def default_transport(request: dict) -> dict:
        calls.append(request)
        return {
            "provider_task_id": "ext-1",
            "status": "completed",
            "result": {"summary": "done"},
            "artifacts": ["patch.diff"],
        }

    provider = RealDelegationProvider(
        transport=transport or default_transport,
        gateway=_gateway() if gateway is None else gateway,
        verifier=verifier,
    )
    return provider, calls


def test_delegation_unavailable_fails_clearly() -> None:
    provider = RealDelegationProvider()
    assert provider.is_available is False
    assert provider.health() is False
    with pytest.raises(DelegationUnavailableError) as exc:
        provider.submit(_payload())
    assert exc.value.error_code == "delegation_unavailable"


def test_delegation_permission_denied_before_external_transfer() -> None:
    provider, calls = _provider(gateway=PermissionGateway(mode=AutonomyMode.INDEPENDENT))
    with pytest.raises(DelegationPermissionError) as exc:
        provider.submit(_payload())
    assert exc.value.rationale_code == "missing_grant"
    assert calls == []


def test_delegation_handoff_is_permission_bound_and_work_verified() -> None:
    provider, calls = _provider(verifier=lambda task, result: task.artifacts == ["patch.diff"])
    task = provider.submit(_payload(), parent_task_id="parent-1")
    assert task.status is DelegationStatus.COMPLETED
    assert provider.is_verified(task.task_id) is False
    handoff = calls[0]
    assert "secret" not in str(handoff)
    assert "do-not-forward" not in str(handoff)
    assert handoff["permission_context"]["inherited"] is True
    assert handoff["permission_context"]["decision"] == "allow"
    assert handoff["parent_task_id"] == "parent-1"
    assert provider.handoff_for(task.task_id) == handoff
    assert provider.verify(task.task_id) is True
    assert provider.is_verified(task.task_id) is True


def test_delegation_without_verifier_never_claims_verified() -> None:
    provider, _ = _provider()
    task = provider.submit(_payload())
    assert provider.verify(task.task_id) is False
    assert provider.is_verified(task.task_id) is False


def test_delegation_progress_and_cancel_use_injected_transport() -> None:
    states = iter(["running", "completed"])

    def transport(request: dict) -> dict:
        if request.get("op", "submit") == "submit":
            return {"provider_task_id": "ext-2", "status": "submitted"}
        if request["op"] == "progress":
            return {"status": next(states), "artifacts": ["a.txt"]}
        return {"status": "cancelled"}

    provider = RealDelegationProvider(transport=transport, gateway=_gateway(action="*"))
    task = provider.submit(_payload())
    assert task.status is DelegationStatus.SUBMITTED
    assert provider.progress(task.task_id).status is DelegationStatus.RUNNING
    assert provider.progress(task.task_id).status is DelegationStatus.COMPLETED
    assert provider.cancel(task.task_id).status is DelegationStatus.CANCELLED


def test_delegation_transport_failure_is_typed() -> None:
    def boom(request: dict) -> dict:
        raise RuntimeError("network down")

    provider = RealDelegationProvider(transport=boom, gateway=_gateway())
    with pytest.raises(DelegationTransportError):
        provider.submit(_payload())


def test_real_delegation_provider_behind_existing_manager_contract() -> None:
    provider, _ = _provider()
    manager = DelegationManager(provider)
    task = manager.submit(_payload(), parent_task_id="parent")
    assert manager.get(task.task_id).status is DelegationStatus.COMPLETED
    assert manager.health() is True


# -- gaming ---------------------------------------------------------------


class FakeOSAdapter:
    def __init__(self) -> None:
        self.foreground = "Game.exe"
        self.frames = 0
        self.inputs: list[tuple[str, GamingAction]] = []
        self.cancelled = 0

    def foreground_window(self) -> str:
        return self.foreground

    def capture_window(self, window: str) -> CapturedFrame:
        self.frames += 1
        return CapturedFrame(data=b"pixels", width=4, height=4)

    def send_input(self, window: str, action: GamingAction) -> None:
        self.inputs.append((window, action))

    def cancel_input(self) -> None:
        self.cancelled += 1


def _window_session(adapter: FakeOSAdapter) -> RealWindowSession:
    return RealWindowSession(
        os_adapter=adapter,
        selected_window="Game.exe",
        availability_probe=lambda: True,
        max_actions_per_second=0,
    )


def test_gaming_unavailable_fails_clearly() -> None:
    import unittest.mock as mock

    # Patch importlib.util.find_spec to control module availability
    # ensuring tests are not dependent on system packages being installed
    with mock.patch(
        "importlib.util.find_spec", side_effect=lambda x: None if x in ("mss", "win32gui") else None
    ):
        session = RealWindowSession(selected_window="Game.exe")
        assert session.is_available is False
        assert "mss" in session.missing_modules
    with pytest.raises(GamingUnavailableError) as exc:
        session.start()
    assert exc.value.error_code == "gaming_unavailable"
    with pytest.raises(GamingUnavailableError):
        session.capture()
    with pytest.raises(GamingUnavailableError):
        session.send_action(GamingAction(keys=["a"]))


def test_gaming_selected_window_capture_and_action_with_injected_os() -> None:
    adapter = FakeOSAdapter()
    session = _window_session(adapter)
    assert session.is_available is True
    session.start()
    observation = session.capture(task_id="t1")
    assert observation.window_handle == "Game.exe"
    assert observation.task_id == "t1"
    assert base64.b64decode(observation.image_data) == b"pixels"
    assert (observation.width, observation.height) == (4, 4)
    action = GamingAction(keys=["a"], action_type=ActionType.KEY)
    assert session.send_action(action) is action
    assert adapter.inputs == [("Game.exe", action)]
    assert session.delivered_actions() == [action]


def test_gaming_foreground_change_blocks_capture_and_input() -> None:
    adapter = FakeOSAdapter()
    session = _window_session(adapter)
    session.start()
    adapter.foreground = "Other.exe"
    with pytest.raises(WindowScopeError):
        session.capture()
    with pytest.raises(WindowScopeError):
        session.send_action(GamingAction(keys=["a"]))
    assert session.is_action_allowed() is False
    assert adapter.inputs == []
    assert adapter.frames == 0


def test_gaming_interrupt_stops_capture_and_input_immediately() -> None:
    adapter = FakeOSAdapter()
    session = _window_session(adapter)
    session.start()
    session.capture()
    session.interrupt()
    assert session.is_interrupted is True
    assert adapter.cancelled == 1
    with pytest.raises(GamingSessionError):
        session.capture()
    with pytest.raises(GamingSessionError):
        session.send_action(GamingAction(keys=["a"]))
    assert adapter.inputs == []


def test_gaming_action_bounds_are_enforced() -> None:
    adapter = FakeOSAdapter()
    session = _window_session(adapter)
    session.start()
    with pytest.raises(GamingActionError):
        session.send_action(GamingAction(keys=[], duration_ms=999999))
    assert adapter.inputs == []
