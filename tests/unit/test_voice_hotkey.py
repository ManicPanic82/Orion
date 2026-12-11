"""Global push-to-talk hotkey: parsing, listener dispatch, and VoiceManager wiring."""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

import pytest

from orion.voice.hotkey import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    WM_HOTKEY,
    GlobalHotkey,
    parse_hotkey,
)
from orion.voice.manager import VoiceManager
from orion.voice.models import VoiceSettings
from orion.voice.providers import MockSTTProvider, MockTTSProvider


def _wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition was not met"
        time.sleep(0.01)


def test_parse_hotkey_supports_modifiers_and_named_keys() -> None:
    assert parse_hotkey("ctrl+shift+space") == (MOD_CONTROL | MOD_SHIFT, 0x20, "ctrl+shift+space")
    assert parse_hotkey("Alt+F9") == (MOD_ALT, 0x78, "alt+f9")


@pytest.mark.parametrize("spec", ["", "space", "ctrl+", "ctrl+bogus", "hyper+x", "ctrl+f25"])
def test_invalid_hotkeys_are_rejected(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_hotkey(spec)


class _FakeUser32:
    def __init__(self, *, register: bool = True) -> None:
        self.register = register
        self.registered: tuple[int, int, int] | None = None
        self.unregistered: list[int] = []
        self.pending = 1
        self.quit = threading.Event()

    def RegisterHotKey(self, _hwnd, hotkey_id, modifiers, virtual_key):
        self.registered = (hotkey_id, modifiers, virtual_key)
        return 1 if self.register else 0

    def UnregisterHotKey(self, _hwnd, hotkey_id):
        self.unregistered.append(hotkey_id)
        return 1

    def GetMessageW(self, msg_ptr, _hwnd, _min, _max):
        if self.pending:
            self.pending -= 1
            message = ctypes.cast(msg_ptr, ctypes.POINTER(wintypes.MSG)).contents
            message.message = WM_HOTKEY
            message.wParam = 1
            return 1
        self.quit.wait(2.0)
        return 0

    @staticmethod
    def GetAsyncKeyState(_virtual_key):
        return 0

    def PostThreadMessageW(self, _thread_id, _message, _wparam, _lparam):
        self.quit.set()
        return 1


class _FakeKernel32:
    @staticmethod
    def GetCurrentThreadId() -> int:
        return 1234


def test_listener_dispatches_press_and_release_then_unregisters() -> None:
    events: list[str] = []
    user32 = _FakeUser32()
    hotkey = GlobalHotkey(
        "ctrl+shift+space",
        on_press=lambda: events.append("press"),
        on_release=lambda: events.append("release"),
        poll_interval_s=0.001,
        user32=user32,
        kernel32=_FakeKernel32(),
    )

    assert hotkey.start() is True
    _wait_for(lambda: events == ["press", "release"])
    hotkey.stop()

    assert user32.registered == (1, MOD_CONTROL | MOD_SHIFT, 0x20)
    assert user32.unregistered == [1]
    assert hotkey.is_registered is False


def test_registration_failure_is_reported_honestly() -> None:
    hotkey = GlobalHotkey(
        "ctrl+shift+space",
        user32=_FakeUser32(register=False),
        kernel32=_FakeKernel32(),
    )

    assert hotkey.start() is False
    assert "already in use" in hotkey.error


class _FakeHotkey:
    instances: list[_FakeHotkey] = []
    start_result = True

    def __init__(self, spec, *, on_press, on_release):
        self.spec = spec
        self.on_press = on_press
        self.on_release = on_release
        self.started = False
        self.stopped = False
        self.error = "hotkey unavailable"
        _FakeHotkey.instances.append(self)

    def start(self) -> bool:
        self.started = True
        return _FakeHotkey.start_result

    def stop(self) -> None:
        self.stopped = True


def test_voice_manager_registers_dispatches_and_stops_the_hotkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orion.voice.manager.GlobalHotkey", _FakeHotkey)
    _FakeHotkey.instances.clear()
    _FakeHotkey.start_result = True
    received: list[str] = []
    manager = VoiceManager(
        stt=MockSTTProvider(transcript="open the pod bay doors"),
        tts=MockTTSProvider(),
        message_callback=received.append,
    )

    assert manager.configure_hotkey("ctrl+shift+space") is True
    hotkey = _FakeHotkey.instances[-1]
    assert hotkey.started is True
    assert hotkey.spec == "ctrl+shift+space"

    assert hotkey.on_press() is True
    hotkey.on_release()
    assert received == ["open the pod bay doors"]

    manager.stop_hotkey()
    assert hotkey.stopped is True


def test_voice_manager_reports_a_failed_hotkey_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orion.voice.manager.GlobalHotkey", _FakeHotkey)
    _FakeHotkey.start_result = False
    manager = VoiceManager(stt=MockSTTProvider(), tts=MockTTSProvider())

    assert manager.configure_hotkey() is False
    assert manager.last_error == "hotkey unavailable"


def test_hotkey_is_not_registered_when_push_to_talk_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orion.voice.manager.GlobalHotkey", _FakeHotkey)
    _FakeHotkey.instances.clear()
    manager = VoiceManager(
        stt=MockSTTProvider(),
        tts=MockTTSProvider(),
        settings=VoiceSettings(push_to_talk_enabled=False),
    )

    assert manager.configure_hotkey() is False
    assert _FakeHotkey.instances == []
