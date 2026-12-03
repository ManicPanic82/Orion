"""Concrete Windows selected-window capture/input adapter.

Implements the :class:`~orion.gaming.adapters_real.WindowOSAdapter` protocol
using ``win32gui``/``win32api`` and ``mss``. The adapter is deliberately narrow:

* it resolves a window by its exact title;
* it captures only the rectangle of that window, never the whole desktop;
* it re-checks that the selected window is still foreground immediately before
  every capture and every input delivery (defence in depth on top of
  ``RealWindowSession``'s scope check);
* it refuses hidden, minimized or vanished windows;
* it releases every held key on ``cancel_input`` and closes each ``mss``
  capture context on every path.

Windows modules are imported lazily and are injectable so the adapter can be
tested without a GUI. No dependency is installed by this module.
"""

from __future__ import annotations

import threading
from typing import Any

from orion.gaming.adapters_real import (
    CapturedFrame,
    GamingCaptureError,
    GamingSessionError,
    WindowScopeError,
)
from orion.gaming.models import ActionType, GamingAction

__all__ = ["WindowsWindowAdapter"]


class WindowsWindowAdapter:
    """A real selected-window adapter for Windows.

    ``selected_window`` is matched against the exact window title reported by
    :meth:`foreground_window`. Windows without a title cannot be selected.
    """

    def __init__(
        self,
        *,
        win32gui: Any = None,
        win32api: Any = None,
        win32con: Any = None,
        mss: Any = None,
    ) -> None:
        self._gui = win32gui
        self._api = win32api
        self._con = win32con
        self._mss = mss
        self._lock = threading.RLock()
        self._held_keys: set[int] = set()
        self.last_error: str | None = None

    # -- lazy imports ------------------------------------------------------

    def _load(self) -> None:
        if self._gui is None:
            import win32gui  # type: ignore[import-not-found]

            self._gui = win32gui
        if self._api is None:
            import win32api  # type: ignore[import-not-found]

            self._api = win32api
        if self._con is None:
            import win32con  # type: ignore[import-not-found]

            self._con = win32con
        if self._mss is None:
            import mss  # type: ignore[import-not-found]

            self._mss = mss

    # -- identity ----------------------------------------------------------

    def foreground_window(self) -> str:
        """Return the foreground window's exact title, or '' if none."""
        self._load()
        try:
            hwnd = self._gui.GetForegroundWindow()
            if not hwnd:
                return ""
            return str(self._gui.GetWindowText(hwnd) or "")
        except Exception as exc:
            self.last_error = f"foreground window check failed ({type(exc).__name__})"
            return ""

    def _resolve_hwnd(self, title: str) -> int:
        if not title or not title.strip():
            raise GamingSessionError("a selected window title is required")
        hwnd = self._gui.FindWindow(None, title)
        if not hwnd:
            raise GamingSessionError(f"selected window is not available: {title!r}")
        return int(hwnd)

    def _require_foreground(self, title: str) -> int:
        """Return the selected HWND only if it is still foreground and usable."""
        hwnd = self._resolve_hwnd(title)
        try:
            foreground = int(self._gui.GetForegroundWindow())
        except Exception as exc:
            raise GamingCaptureError(f"foreground check failed ({type(exc).__name__})") from exc
        if foreground != hwnd:
            raise WindowScopeError(
                f"selected window {title!r} is no longer foreground",
                details={"selected": title},
            )
        try:
            if not self._gui.IsWindowVisible(hwnd) or self._gui.IsIconic(hwnd):
                raise GamingCaptureError(f"selected window is hidden or minimized: {title!r}")
        except GamingCaptureError:
            raise
        except Exception as exc:
            raise GamingCaptureError(f"window state check failed ({type(exc).__name__})") from exc
        return hwnd

    # -- capture -----------------------------------------------------------

    def capture_window(self, window: str) -> CapturedFrame:
        """Capture only the rectangle of ``window``; never the full desktop."""
        self._load()
        with self._lock:
            hwnd = self._require_foreground(window)
            try:
                left, top, right, bottom = self._gui.GetWindowRect(hwnd)
            except Exception as exc:
                raise GamingCaptureError(
                    f"window rectangle unavailable ({type(exc).__name__})"
                ) from exc
            width = int(right) - int(left)
            height = int(bottom) - int(top)
            if width <= 0 or height <= 0:
                raise GamingCaptureError("selected window has an empty rectangle")
            monitor = {"left": int(left), "top": int(top), "width": width, "height": height}
            screencap = None
            try:
                screencap = self._mss.mss()
                shot = screencap.grab(monitor)
                data = bytes(shot.rgb)
            except Exception as exc:
                raise GamingCaptureError(f"capture failed ({type(exc).__name__})") from exc
            finally:
                if screencap is not None:
                    try:
                        screencap.close()
                    except Exception:
                        self.last_error = "capture context cleanup failed"
            return CapturedFrame(data=data, width=width, height=height)

    # -- input -------------------------------------------------------------

    def _virtual_key(self, key: str) -> int:
        if len(key) == 1:
            result = self._api.VkKeyScan(key)
            if isinstance(result, tuple):
                return int(result[0])
            return int(result) & 0xFF
        named = {
            "enter": self._con.VK_RETURN,
            "escape": self._con.VK_ESCAPE,
            "esc": self._con.VK_ESCAPE,
            "space": self._con.VK_SPACE,
            "tab": self._con.VK_TAB,
            "shift": self._con.VK_SHIFT,
            "ctrl": self._con.VK_CONTROL,
            "alt": self._con.VK_MENU,
        }
        return int(named.get(key.casefold(), 0))

    def send_input(self, window: str, action: GamingAction) -> None:
        """Deliver one bounded key/mouse action to the selected foreground window."""
        self._load()
        with self._lock:
            self._require_foreground(window)
            if action.action_type is ActionType.KEY:
                for key in action.keys:
                    vk = self._virtual_key(key)
                    if not vk:
                        raise GamingSessionError(f"unsupported key: {key!r}")
                    self._api.keybd_event(vk, 0, 0, 0)
                    self._held_keys.add(vk)
                    self._api.keybd_event(vk, 0, self._con.KEYEVENTF_KEYUP, 0)
                    self._held_keys.discard(vk)
            elif action.action_type is ActionType.MOUSE:
                if action.coords is not None:
                    self._api.SetCursorPos(int(action.coords[0]), int(action.coords[1]))
                button = action.button.casefold()
                down = {
                    "left": self._con.MOUSEEVENTF_LEFTDOWN,
                    "right": self._con.MOUSEEVENTF_RIGHTDOWN,
                    "middle": self._con.MOUSEEVENTF_MIDDLEDOWN,
                }.get(button)
                up = {
                    "left": self._con.MOUSEEVENTF_LEFTUP,
                    "right": self._con.MOUSEEVENTF_RIGHTUP,
                    "middle": self._con.MOUSEEVENTF_MIDDLEUP,
                }.get(button)
                if down is not None and up is not None:
                    self._api.mouse_event(down, 0, 0, 0, 0)
                    self._api.mouse_event(up, 0, 0, 0, 0)
            else:
                raise GamingSessionError(f"unsupported action type: {action.action_type.value}")

    def cancel_input(self) -> None:
        """Release every key this adapter may still be holding (synchronous)."""
        with self._lock:
            if self._api is None or self._con is None:
                return
            for vk in list(self._held_keys):
                try:
                    self._api.keybd_event(vk, 0, self._con.KEYEVENTF_KEYUP, 0)
                except Exception as exc:
                    self.last_error = f"key release failed ({type(exc).__name__})"
            self._held_keys.clear()

    def available(self) -> bool:
        """Whether the concrete adapter's dependencies can be loaded."""
        try:
            self._load()
            return all(
                module is not None for module in (self._gui, self._api, self._con, self._mss)
            )
        except Exception:
            return False
