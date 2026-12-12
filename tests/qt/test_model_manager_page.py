"""Model Manager page controls for the Orion-managed llama.cpp server."""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QPushButton

from orion.models.manager import ModelManager
from orion.models.profile import BaseModelRef, ModelProfile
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
    qtbot.waitUntil(lambda: page.findChild(QPushButton, "ModelServerStop").isEnabled())

    qtbot.mouseClick(page.findChild(QPushButton, "ModelServerStop"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: runtime.calls == ["start", "stop"])


def test_page_without_a_runtime_has_no_server_controls(qtbot) -> None:
    page = ModelManagerPage(ModelManager())
    qtbot.addWidget(page)

    assert page.findChild(QPushButton, "ModelServerStart") is None
    assert page.findChild(QPushButton, "ModelServerStop") is None


def test_page_loads_a_profile_on_a_worker_without_blocking(qtbot) -> None:
    manager = ModelManager()
    profile = ModelProfile(
        profile_id="switch-me", base_model=BaseModelRef(identity="model", backend="mock")
    )
    manager.register(profile)
    gate = threading.Event()
    calls: list[str] = []

    def blocking_load(loaded) -> object:
        calls.append(loaded.profile_id_or_name)
        gate.wait(5)
        return loaded

    manager.load_profile = blocking_load  # type: ignore[method-assign]
    page = ModelManagerPage(manager)
    qtbot.addWidget(page)
    profile_item = page.findChild(QListWidget).item(0)
    assert profile_item is not None
    assert "Routing: not configured" in profile_item.text()
    page.findChild(QListWidget).setCurrentRow(0)

    qtbot.mouseClick(page._load_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: calls == ["switch-me"])
    # The worker is still blocked in the fake load: the GUI thread was free.
    assert page._worker is not None
    gate.set()
    qtbot.waitUntil(lambda: page._worker is None)


def test_automatic_routing_toggle_updates_runtime_and_persists(qtbot, tmp_path):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QCheckBox

    from orion.config.settings import Settings
    from orion.config.store import SettingsStore

    settings = Settings()
    store = SettingsStore(tmp_path / "settings.json")
    conversation = SimpleNamespace(routing_enabled=False)
    page = ModelManagerPage(
        ModelManager(),
        conversation_manager=conversation,
        settings=settings,
        settings_store=store,
    )
    qtbot.addWidget(page)
    toggle = page.findChild(QCheckBox, "AutoModelRouting")
    assert toggle is not None and not toggle.isChecked()

    qtbot.mouseClick(toggle, Qt.MouseButton.LeftButton)

    assert conversation.routing_enabled is True
    assert settings.ui.auto_model_routing is True
    assert SettingsStore(tmp_path / "settings.json").load().settings.ui.auto_model_routing is True

    qtbot.mouseClick(toggle, Qt.MouseButton.LeftButton)
    assert conversation.routing_enabled is False
    assert settings.ui.auto_model_routing is False
