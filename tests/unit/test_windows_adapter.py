"""Tests for the concrete Windows selected-window adapter.

These tests inject fake win32/mss modules. They exercise real adapter logic —
scope checks, capture bounds, input routing and cleanup — without capturing a
real screen or sending real input.
"""

from __future__ import annotations

import pytest

from orion.gaming.adapters_real import (
    CapturedFrame,
    GamingCaptureError,
    GamingSessionError,
    RealWindowSession,
    WindowScopeError,
)
from orion.gaming.models import ActionType, CaptureState, GamingAction
from orion.gaming.windows_adapter import WindowsWindowAdapter


class FakeGui:
    def __init__(self, *, title="Game", hwnd=100, visible=True, iconic=False):
        self.title = title
        self.hwnd = hwnd
        self.visible = visible
        self.iconic = iconic
        self.foreground = hwnd
        self.rect = (10, 20, 110, 220)

    def GetForegroundWindow(self):
        return self.foreground

    def GetWindowText(self, hwnd):
        return self.title if hwnd == self.hwnd else ""

    def FindWindow(self, cls, name):
        # Any other named window exists but is not the foreground/selected one.
        if name == self.title:
            return self.hwnd
        return 999 if name else 0

    def IsWindowVisible(self, hwnd):
        return self.visible

    def IsIconic(self, hwnd):
        return self.iconic

    def GetWindowRect(self, hwnd):
        return self.rect


class FakeApi:
    def __init__(self):
        self.calls = []
        self.held = set()

    def VkKeyScan(self, key):
        return ord(key.upper())

    def keybd_event(self, vk, scan, flags, extra):
        self.calls.append(("key", vk, flags))
        if flags == 0:
            self.held.add(vk)
        else:
            self.held.discard(vk)

    def SetCursorPos(self, x, y):
        self.calls.append(("move", x, y))

    def mouse_event(self, flags, x, y, data, extra):
        self.calls.append(("mouse", flags))


class FakeCon:
    VK_RETURN = 13
    VK_ESCAPE = 27
    VK_SPACE = 32
    VK_TAB = 9
    VK_SHIFT = 16
    VK_CONTROL = 17
    VK_MENU = 18
    KEYEVENTF_KEYUP = 2
    MOUSEEVENTF_LEFTDOWN = 2
    MOUSEEVENTF_LEFTUP = 4
    MOUSEEVENTF_RIGHTDOWN = 8
    MOUSEEVENTF_RIGHTUP = 16
    MOUSEEVENTF_MIDDLEDOWN = 32
    MOUSEEVENTF_MIDDLEUP = 64


class FakeShot:
    rgb = b"\x01\x02\x03"


class FakeScreencap:
    def __init__(self):
        self.monitors = []
        self.closed = False

    def grab(self, monitor):
        self.monitors.append(dict(monitor))
        return FakeShot()

    def close(self):
        self.closed = True


class FakeMss:
    def __init__(self, cap):
        self.cap = cap

    def mss(self):
        return self.cap


def _adapter(**kwargs):
    gui = FakeGui(**kwargs)
    api = FakeApi()
    con = FakeCon()
    cap = FakeScreencap()
    adapter = WindowsWindowAdapter(win32gui=gui, win32api=api, win32con=con, mss=FakeMss(cap))
    return adapter, gui, api, cap


def test_foreground_window_returns_selected_title():
    adapter, *_ = _adapter()
    assert adapter.foreground_window() == "Game"
    assert adapter.available() is True


def test_capture_only_selected_window_rectangle():
    adapter, _gui, _api, cap = _adapter()
    frame = adapter.capture_window("Game")
    assert isinstance(frame, CapturedFrame)
    assert (frame.width, frame.height) == (100, 200)
    assert frame.data == b"\x01\x02\x03"
    assert cap.monitors == [{"left": 10, "top": 20, "width": 100, "height": 200}]
    assert cap.closed is True  # resource released


def test_capture_rejects_wrong_window():
    adapter, *_ = _adapter()
    with pytest.raises(WindowScopeError):
        adapter.capture_window("Other Game")


def test_capture_rejects_minimized_window():
    adapter, *_ = _adapter(iconic=True)
    with pytest.raises(GamingCaptureError, match="minimized"):
        adapter.capture_window("Game")


def test_capture_rejects_hidden_window():
    adapter, *_ = _adapter(visible=False)
    with pytest.raises(GamingCaptureError, match="hidden"):
        adapter.capture_window("Game")


def test_input_only_reaches_selected_foreground_window():
    adapter, _gui, api, _cap = _adapter()
    action = GamingAction(action_type=ActionType.KEY, keys=["a", "b"])
    adapter.send_input("Game", action)
    # Each key produces a key-down then a key-up; both must be released.
    assert [c[1] for c in api.calls] == [ord("A"), ord("A"), ord("B"), ord("B")]
    assert [c[2] for c in api.calls] == [0, FakeCon.KEYEVENTF_KEYUP, 0, FakeCon.KEYEVENTF_KEYUP]
    assert api.held == set()  # no keys left held after delivery


def test_input_rejects_wrong_window():
    adapter, _gui, api, _cap = _adapter()
    with pytest.raises(WindowScopeError):
        adapter.send_input("Other", GamingAction(action_type=ActionType.KEY, keys=["a"]))
    assert api.calls == []


def test_mouse_action_uses_coordinates():
    adapter, _gui, api, _cap = _adapter()
    adapter.send_input(
        "Game", GamingAction(action_type=ActionType.MOUSE, button="left", coords=(50, 60))
    )
    types = [c[0] for c in api.calls]
    assert types == ["move", "mouse", "mouse"]


def test_cancel_releases_held_keys():
    adapter, _gui, api, _cap = _adapter()
    api.held.add(ord("A"))
    adapter._held_keys.add(ord("A"))
    adapter.cancel_input()
    assert api.held == set()
    assert adapter._held_keys == set()


def test_missing_window_is_a_session_error():
    adapter, *_ = _adapter()
    with pytest.raises(GamingSessionError):
        adapter.capture_window("")


def test_concrete_adapter_drives_real_window_session():
    """The concrete adapter works through the real selected-window session."""
    adapter, _gui, api, cap = _adapter()
    session = RealWindowSession(os_adapter=adapter, selected_window="Game")
    assert session.is_mock is False
    assert session.is_available is True

    assert session.start("Game") is CaptureState.ACTIVE
    observation = session.capture()
    assert observation.window_handle == "Game"
    assert observation.width == 100 and observation.height == 200
    assert cap.closed is True

    delivered = session.send_action(GamingAction(action_type=ActionType.KEY, keys=["a"]))
    assert delivered in session.delivered_actions()
    assert api.held == set()

    assert session.interrupt() is CaptureState.STOPPED
    assert session.is_interrupted is True
    # No input is allowed after interrupt.
    with pytest.raises(GamingSessionError):
        session.send_action(GamingAction(action_type=ActionType.KEY, keys=["a"]))
