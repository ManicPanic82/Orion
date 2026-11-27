"""Voice (Phase 9): microphone state and speech provider health."""

from __future__ import annotations

from typing import Any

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

        refresh_row = QHBoxLayout()
        refresh_row.addStretch(1)
        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.setObjectName("RefreshButton")
        self._refresh_button.clicked.connect(self.refresh)
        refresh_row.addWidget(self._refresh_button, 0)
        outer.addLayout(refresh_row)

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
