"""Command Centre behaviour, free of Qt.

The page widget renders what this object exposes. Validation, provider calls, and
console side effects happen here so they are testable without a QApplication.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from orion.config.settings import Severity
from orion.state.models import MAX_COMMAND_LENGTH, AppSnapshot, CommandResult
from orion.state.provider import StateProvider
from orion.ui.viewmodels.console_vm import ConsoleEntry, ConsoleViewModel

__all__ = ["CommandCentreViewModel", "COMMAND_MAX_LENGTH"]

COMMAND_MAX_LENGTH = MAX_COMMAND_LENGTH


class CommandCentreViewModel:
    """Coordinates snapshots and command submissions for the Command Centre."""

    def __init__(
        self,
        provider: StateProvider,
        console: ConsoleViewModel,
        request_id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._provider = provider
        self._console = console
        self._request_id_factory = request_id_factory or (lambda: uuid.uuid4().hex)
        self._last_result: CommandResult | None = None

    @property
    def provider(self) -> StateProvider:
        return self._provider

    @property
    def last_result(self) -> CommandResult | None:
        return self._last_result

    def snapshot(self) -> AppSnapshot:
        return self._provider.snapshot()

    def can_submit(self, text: str) -> bool:
        stripped = text.strip()
        return bool(stripped) and len(stripped) <= COMMAND_MAX_LENGTH

    def submit(self, text: str) -> CommandResult:
        """Validate and submit ``text``, mirroring the outcome into the console."""
        prepared = self.prepare_submission(text)
        if isinstance(prepared, CommandResult):
            self.record_result(prepared)
            return prepared
        stripped, request_id = prepared
        result = self._provider.submit_command(stripped, request_id)
        self.record_result(result)
        return result

    def prepare_submission(self, text: str) -> tuple[str, str] | CommandResult:
        """Validate UI input and allocate its stable idempotency request ID."""
        stripped = text.strip()
        request_id = str(self._request_id_factory())
        if not stripped:
            return CommandResult(request_id, False, True, "Enter an objective before submitting.")
        if len(stripped) > COMMAND_MAX_LENGTH:
            return CommandResult(
                request_id,
                False,
                True,
                f"Objective exceeds {COMMAND_MAX_LENGTH} characters.",
            )
        return stripped, request_id

    def record_result(self, result: CommandResult) -> None:
        """Update UI-owned result/console state after a provider call returns."""
        self._last_result = result
        severity = Severity.INFO if result.accepted else Severity.WARNING
        self._console.append(severity, "composer", result.message)

    def seed_events(self, snapshot: AppSnapshot) -> None:
        """Copy the first authoritative snapshot's event history to the console."""
        self._console.extend(
            ConsoleEntry(
                timestamp=event.timestamp,
                severity=event.severity,
                source=event.source,
                message=event.message,
            )
            for event in snapshot.events
        )
