"""Model Manager page controls for the Orion-managed llama.cpp server."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from orion.models.manager import ModelManager
from orion.ui.pages.model_manager import ModelManagerPage


class _FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.running = False

    def status(self) -> dict[str, object]:
        return {
            "state": "running" if self.running else "stopped",
            "pid": 4321 if self.running else None,
            "endpoint": "http://127.0.0.1:8093/v1",
            "owned": self.running,
            "adopted": False,
            "restarts": 0,
            "auto_restart": True,
            "last_error": None,
        }

    def start(self) -> dict[str, object]:
        self.calls.append("start")
        self.running = True
        return self.status()

    def stop(self) -> dict[str, object]:
        self.calls.append("stop")
        self.running = False
        return self.status()


def test_page_starts_and_stops_the_managed_server(qtbot) -> None:
    runtime = _FakeRuntime()
    page = ModelManagerPage(ModelManager(), llama_server=runtime)  # type: ignore[arg-type]
    qtbot.addWidget(page)

    start = page.findChild(QPushButton, "ModelServerStart")
    stop = page.findChild(QPushButton, "ModelServerStop")
    assert start is not None and stop is not None
    assert start.isEnabled() is True
    assert stop.isEnabled() is False

    qtbot.mouseClick(start, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: runtime.calls == ["start"])
    qtbot.waitUntil(lambda: page.findChild(QPushButton, "ModelServerStart").isEnabled() is False)
    assert page.findChild(QPushButton, "ModelServerStop").isEnabled() is True

    qtbot.mouseClick(page.findChild(QPushButton, "ModelServerStop"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: runtime.calls == ["start", "stop"])


def test_page_without_a_runtime_has_no_server_controls(qtbot) -> None:
    page = ModelManagerPage(ModelManager())
    qtbot.addWidget(page)

    assert page.findChild(QPushButton, "ModelServerStart") is None
    assert page.findChild(QPushButton, "ModelServerStop") is None
