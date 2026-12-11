"""The state seam between the presentation layer and whatever owns the truth.

The shipped Workstation uses :class:`orion.ui.core_state_provider.CoreStateProvider`
(embedded Core or remote loopback client). :class:`orion.mock.state_provider.MockStateProvider`
remains an explicitly labelled, deterministic provider for tests and offline UI
demos. The window depends on this protocol, not on either implementation, so
replacing one with the other is a composition change rather than a UI rewrite.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from orion.state.models import AppSnapshot, CommandResult

__all__ = ["StateProvider"]


@runtime_checkable
class StateProvider(Protocol):
    """Authoritative state and command intake for the Operations Centre."""

    @property
    def is_mock(self) -> bool:
        """True when this provider produces simulated state."""
        ...

    def snapshot(self) -> AppSnapshot:
        """Return the current authoritative snapshot."""
        ...

    def submit_command(self, text: str, request_id: str) -> CommandResult:
        """Submit a user command.

        Implementations must validate ``text`` and must never claim work was
        performed that they did not perform.
        """
        ...

    def cancel_task(self, task_id: str) -> object:
        """Request cancellation and return the latest authoritative task state."""
        ...

    def approve_task(self, task_id: str, plan_hash: str) -> object: ...

    def reject_task(self, task_id: str) -> object: ...

    def resident_ai_status(self) -> dict[str, object]: ...

    def conversations(self) -> object: ...

    def create_conversation(self, title: str = "New conversation") -> object: ...

    def conversation(self, conversation_id: str) -> dict[str, object]: ...

    def stream_conversation_message(
        self, conversation_id: str, text: str, on_delta: Callable[[str], None]
    ) -> dict[str, object]: ...

    def cancel_conversation(self, conversation_id: str) -> bool: ...
