"""Voice (Phase 9): microphone state and speech provider health."""

from __future__ import annotations

from typing import Any

from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from orion.ui.viewmodels.voice_vm import VoiceSnapshot, VoiceViewModel
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["VoicePage"]

_STATUS = {
    "MOCK": ("MOCK", "mock"),
    "OPERATIONAL": ("OPERATIONAL", "operational"),
}


class VoicePage(QWidget):
    """Read-only voice state; no mic toggle, speech or transcript is produced here."""

    def __init__(
        self,
        provider: Any = None,
        view_model: VoiceViewModel | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("VoicePage")
        self._vm = view_model or VoiceViewModel.from_provider(provider)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("Voice", self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        subtitle = QLabel(
            "Push-to-talk state and provider health from Core. No audio, transcript or "
            "spoken text is shown here.",
            self,
        )
        subtitle.setProperty("role", "subtitle")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        status_card = Card("Voice providers", "Provider wiring reported by Orion Core.", self)
        self._status_pill = StatusPill("UNAVAILABLE", "unavailable", status_card)
        status_card.add_header_widget(self._status_pill)
        self._status_text = QLabel("", status_card)
        self._status_text.setProperty("role", "muted")
        self._status_text.setWordWrap(True)
        status_card.add_widget(self._status_text)
        outer.addWidget(status_card)

        state_card = Card("Microphone and settings", "Reported privacy and voice settings.", self)
        self._state_list = self._read_only_list(state_card, "VoiceStateList")
        outer.addWidget(state_card)

        providers_card = Card("Speech providers", "Health and wiring of STT and TTS.", self)
        self._providers_list = self._read_only_list(providers_card, "VoiceProvidersList")
        outer.addWidget(providers_card)

        control_row = QHBoxLayout()
        self._ptt_start = QPushButton("Start push-to-talk", self)
        self._ptt_start.setObjectName("PushToTalkStart")
        self._ptt_start.clicked.connect(self._start_ptt)
        control_row.addWidget(self._ptt_start)
        self._ptt_stop = QPushButton("Stop and submit", self)
        self._ptt_stop.setObjectName("PushToTalkStop")
        self._ptt_stop.clicked.connect(self._stop_ptt)
        control_row.addWidget(self._ptt_stop)
        self._stop_speech = QPushButton("Stop speaking", self)
        self._stop_speech.setObjectName("StopSpeaking")
        self._stop_speech.clicked.connect(self._stop_speech_clicked)
        control_row.addWidget(self._stop_speech)
        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.setObjectName("RefreshButton")
        self._refresh_button.clicked.connect(self.refresh)
        control_row.addWidget(self._refresh_button, 0)
        control_row.addStretch(1)
        outer.addLayout(control_row)

        self._voice_action = QLabel("No voice action yet.", self)
        self._voice_action.setProperty("role", "muted")
        self._voice_action.setWordWrap(True)
        outer.addWidget(self._voice_action)

        start_shortcut = QShortcut(QKeySequence("Ctrl+Shift+M"), self)
        start_shortcut.activated.connect(self._start_ptt)
        stop_shortcut = QShortcut(QKeySequence("Ctrl+Shift+T"), self)
        stop_shortcut.activated.connect(self._stop_ptt)

        self.refresh()

    def _start_ptt(self) -> None:
        ok = self._vm.start_push_to_talk()
        self._voice_action.setText(
            "Listening started." if ok else "Push-to-talk unavailable; check mic state."
        )

    def _stop_ptt(self) -> None:
        text = self._vm.stop_push_to_talk()
        self._voice_action.setText(
            f"Transcript submitted: {text[:120]}" if text else "No transcript available."
        )
        self.refresh()

    def _stop_speech_clicked(self) -> None:
        self._vm.stop_speaking()
        self._voice_action.setText("Speech interrupted.")
        self.refresh()

    # -- display -----------------------------------------------------------

    @staticmethod
    def _read_only_list(card: Card, object_name: str) -> QListWidget:
        widget = QListWidget(card)
        widget.setObjectName(object_name)
        widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        card.add_widget(widget)
        return widget

    @staticmethod
    def _fill(widget: QListWidget, rows: tuple[str, ...], empty_text: str) -> None:
        widget.clear()
        for text in rows or (empty_text,):
            widget.addItem(QListWidgetItem(text))

    def refresh(self) -> None:
        snapshot: VoiceSnapshot = self._vm.snapshot()
        text, tone = _STATUS.get(snapshot.status, ("UNAVAILABLE", "unavailable"))
        self._status_pill.setText(text)
        self._status_pill.set_tone(tone)
        self._status_text.setText(snapshot.reason or "Voice providers are connected to Core.")
        self._fill(
            self._state_list,
            tuple(row.display() for row in snapshot.rows),
            "No voice state is available." if snapshot.status != "UNAVAILABLE" else snapshot.reason,
        )
        self._fill(
            self._providers_list,
            tuple(row.display() for row in snapshot.providers),
            "No provider state is available."
            if snapshot.status != "UNAVAILABLE"
            else snapshot.reason,
        )
