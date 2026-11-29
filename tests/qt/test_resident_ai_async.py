from __future__ import annotations

import time

from orion.state.models import ComponentStatus, StatusKind
from orion.ui.pages.resident_ai import ResidentAIChatPage


class SlowViewModel:
    conversation_id = "chat-1"

    def conversations(self):
        time.sleep(0.15)
        return [{"conversation_id": "chat-1", "title": "Saved"}]

    def create_conversation(self):
        return self.conversation_id

    def load_conversation(self, _identifier):
        time.sleep(0.15)
        return []

    def model_status(self):
        time.sleep(0.15)
        return ComponentStatus("resident_ai", "CONNECTED", StatusKind.OPERATIONAL, "test model")

    def can_send(self, text):
        return bool(text.strip())

    def stream_reply(self, _text, _callback):
        time.sleep(0.15)

    def cancel_generation(self):
        return True

    def create_task(self, _text, _request_id):
        return type("Result", (), {"message": "accepted"})()


class Console:
    def append(self, *_args):
        pass


def test_resident_ai_page_keeps_gui_timer_responsive_during_core_calls(qtbot):
    started = time.monotonic()
    page = ResidentAIChatPage(SlowViewModel())
    qtbot.addWidget(page)
    construction_time = time.monotonic() - started
    assert construction_time < 0.1

    ticks = []
    from PySide6.QtCore import QTimer

    timer = QTimer(page)
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    qtbot.waitUntil(lambda: page.conversation_picker().count() == 1, timeout=1500)
    qtbot.wait(50)
    assert len(ticks) >= 2
