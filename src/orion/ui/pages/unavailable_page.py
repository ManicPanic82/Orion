"""Honest placeholder for a page needing local Core service access.

In remote mode the Workstation is a client of an independently running Core.
Pages that need in-process service objects cannot be rendered from the API
snapshot; they must say so instead of showing stale or invented state.
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from orion.navigation import NavDestination
from orion.ui.widgets.card import Card
from orion.ui.widgets.status_pill import StatusPill

__all__ = ["UnavailablePage"]


class UnavailablePage(QWidget):
    """States why a destination cannot be shown in the current connection mode."""

    def __init__(
        self, nav_destination: NavDestination, reason: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.nav_destination = nav_destination
        self.setObjectName("UnavailablePage")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel(nav_destination.label, self)
        title.setProperty("role", "display")
        outer.addWidget(title)

        card = Card("Not available in this connection mode", None, self)
        card.add_header_widget(StatusPill("UNAVAILABLE", "unavailable", card))
        body = QLabel(reason, card)
        body.setWordWrap(True)
        card.add_widget(body)
        outer.addWidget(card)
        outer.addStretch(1)
