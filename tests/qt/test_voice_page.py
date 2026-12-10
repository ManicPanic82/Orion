"""Voice page wires push-to-talk and stop-speaking controls and shortcuts."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QPushButton

from orion.ui.pages.voice import VoicePage
from orion.ui.viewmodels.voice_vm import VoiceRow, VoiceSnapshot


class _FakeVoice:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def snapshot(self) -> VoiceSnapshot:
        return VoiceSnapshot(
            status="UNAVAILABLE",
            reason="voice providers are not configured in this test",
            rows=(VoiceRow("Microphone", "disabled"),),
            providers=(),
        )

    def start_push_to_talk(self) -> bool:
        self.calls.append("start")
        return True

    def stop_push_to_talk(self) -> str:
        self.calls.append("stop")
        return "hello orion"

    def stop_speaking(self) -> None:
        self.calls.append("stop-speaking")


def _shortcut(page: VoicePage, sequence: str) -> QShortcut:
    for shortcut in page.findChildren(QShortcut):
        if shortcut.key() == QKeySequence(sequence):
            return shortcut
    raise AssertionError(f"missing shortcut {sequence}")


def test_voice_page_buttons_drive_the_view_model(qtbot) -> None:
    fake = _FakeVoice()
    page = VoicePage(view_model=fake)  # type: ignore[arg-type]
    qtbot.addWidget(page)

    qtbot.mouseClick(page.findChild(QPushButton, "PushToTalkStart"), Qt.MouseButton.LeftButton)
    qtbot.mouseClick(page.findChild(QPushButton, "PushToTalkStop"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "stop" in fake.calls)
    qtbot.mouseClick(page.findChild(QPushButton, "StopSpeaking"), Qt.MouseButton.LeftButton)

    assert fake.calls == ["start", "stop", "stop-speaking"]


def test_voice_page_shortcuts_drive_the_view_model(qtbot) -> None:
    fake = _FakeVoice()
    page = VoicePage(view_model=fake)  # type: ignore[arg-type]
    qtbot.addWidget(page)

    _shortcut(page, "Ctrl+Shift+M").activated.emit()
    _shortcut(page, "Ctrl+Shift+T").activated.emit()
    qtbot.waitUntil(lambda: "stop" in fake.calls)

    assert fake.calls == ["start", "stop"]
