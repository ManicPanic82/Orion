"""Global push-to-talk hotkey for Windows (``RegisterHotKey`` + message loop).

The listener owns one thread with a Win32 message loop. ``RegisterHotKey``
delivers only the press, so the thread polls the key state until release and
dispatches both callbacks there. Nothing is registered until ``start()`` is
called, and ``stop()`` always unregisters.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any

__all__ = [
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_SHIFT",
    "MOD_WIN",
    "GlobalHotkey",
    "parse_hotkey",
]

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_HOTKEY_ID = 1
_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}
_NAMED_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}
_FUNCTION_KEY_RE = re.compile(r"f(\d{1,2})", re.I)


def _virtual_key(name: str) -> int:
    if name in _NAMED_KEYS:
        return _NAMED_KEYS[name]
    function = _FUNCTION_KEY_RE.fullmatch(name)
    if function is not None:
        number = int(function.group(1))
        if 1 <= number <= 24:
            return 0x70 + number - 1
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"unsupported hotkey key: {name!r}")


def parse_hotkey(spec: str) -> tuple[int, int, str]:
    """Parse ``ctrl+shift+space`` into ``(modifiers, virtual_key, name)``."""
    parts = [part.strip().lower() for part in str(spec or "").split("+") if part.strip()]
    if len(parts) < 2:
        raise ValueError("a hotkey needs at least one modifier and one key")
    modifiers = 0
    for part in parts[:-1]:
        if part not in _MODIFIERS:
            raise ValueError(f"unsupported hotkey modifier: {part!r}")
        modifiers |= _MODIFIERS[part]
    return modifiers, _virtual_key(parts[-1]), "+".join(parts)


class GlobalHotkey:
    """One system-wide hotkey with press/release callbacks."""

    def __init__(
        self,
        spec: str = "ctrl+shift+space",
        *,
        on_press: Callable[[], None] | None = None,
        on_release: Callable[[], None] | None = None,
        poll_interval_s: float = 0.02,
        user32: Any = None,
        kernel32: Any = None,
    ) -> None:
        self._modifiers, self._virtual_key, self._name = parse_hotkey(spec)
        self._on_press = on_press or (lambda: None)
        self._on_release = on_release or (lambda: None)
        self._poll_interval_s = float(poll_interval_s)
        self._user32 = user32
        self._kernel32 = kernel32
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._registered = False
        self._error = ""

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_registered(self) -> bool:
        return self._registered

    @property
    def error(self) -> str:
        return self._error

    def start(self) -> bool:
        """Register the hotkey and return whether it was accepted."""
        thread = self._thread
        if thread is not None and thread.is_alive():
            return self._registered
        if os.name != "nt" and (self._user32 is None or self._kernel32 is None):
            self._error = "global hotkeys require Windows"
            return False
        self._ready.clear()
        self._registered = False
        self._error = ""
        self._thread = threading.Thread(target=self._run, name="orion-hotkey-listener", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self._registered

    def stop(self) -> None:
        """Post the message-loop quit and wait for unregistration."""
        thread = self._thread
        if thread is None:
            return
        if self._thread_id:
            with contextlib.suppress(Exception):
                self._api().PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        thread.join(timeout=2.0)
        self._thread = None

    # -- internals ---------------------------------------------------------

    def _api(self) -> Any:
        if self._user32 is not None:
            return self._user32
        return ctypes.windll.user32

    def _kernel(self) -> Any:
        if self._kernel32 is not None:
            return self._kernel32
        return ctypes.windll.kernel32

    def _key_is_down(self, user32: Any) -> bool:
        try:
            return bool(user32.GetAsyncKeyState(self._virtual_key) & 0x8000)
        except Exception:
            return False

    def _run(self) -> None:
        user32 = self._api()
        self._thread_id = int(self._kernel().GetCurrentThreadId())
        try:
            if not user32.RegisterHotKey(None, _HOTKEY_ID, self._modifiers, self._virtual_key):
                self._error = "the hotkey is already in use or could not be registered"
                return
            self._registered = True
            self._ready.set()
            message = _message()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == WM_HOTKEY and int(message.wParam) == _HOTKEY_ID:
                    self._on_press()
                    while self._key_is_down(user32):
                        time.sleep(self._poll_interval_s)
                    self._on_release()
        finally:
            if self._registered:
                with contextlib.suppress(Exception):
                    user32.UnregisterHotKey(None, _HOTKEY_ID)
            self._registered = False
            self._ready.set()


def _message() -> Any:
    from ctypes import wintypes

    return wintypes.MSG()
