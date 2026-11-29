"""Resident AI application view model over Core-owned conversations."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from orion.config.settings import Severity
from orion.state.models import MAX_COMMAND_LENGTH, CommandResult, ComponentStatus, StatusKind
from orion.state.provider import StateProvider
from orion.ui.viewmodels.console_vm import ConsoleViewModel

__all__ = ["ResidentAIViewModel"]


class ResidentAIViewModel:
    def __init__(
        self,
        provider: StateProvider,
        console: ConsoleViewModel,
        *,
        max_chars: int = MAX_COMMAND_LENGTH,
    ) -> None:
        self._provider = provider
        self._console = console
        self._max_chars = max_chars
        self._conversation_id = ""
        self._messages: list[dict[str, str]] = []

    @property
    def max_chars(self) -> int:
        return self._max_chars

    @property
    def conversation_id(self) -> str:
        return self._conversation_id

    def conversations(self):
        return self._provider.conversations()

    def create_conversation(self) -> str:
        conversation = self._provider.create_conversation()
        self._conversation_id = self._field(conversation, "conversation_id")
        self._messages.clear()
        return self._conversation_id

    def load_conversation(self, conversation_id: str) -> list[dict[str, str]]:
        payload = self._provider.conversation(conversation_id)
        self._conversation_id = conversation_id
        raw = payload.get("messages", [])
        self._messages = [
            {
                "message_id": self._field(message, "message_id"),
                "role": self._field(message, "role"),
                "content": self._field(message, "content"),
                "created_at": self._field(message, "created_at"),
                "status": self._field(message, "status"),
            }
            for message in raw
        ]
        return list(self._messages)

    def messages(self) -> list[dict[str, str]]:
        return list(self._messages)

    def model_status(self) -> ComponentStatus:
        status = self._provider.resident_ai_status()
        connected = bool(status.get("connected", False))
        mock = bool(status.get("mock", False))
        model = str(status.get("model", "") or "")
        provider = str(status.get("provider", "unknown") or "unknown")
        error = str(status.get("error", "") or "")
        kind = (
            StatusKind.MOCK
            if mock and connected
            else StatusKind.OPERATIONAL
            if connected
            else StatusKind.DEGRADED
        )
        label = "MOCK" if mock and connected else "CONNECTED" if connected else "UNAVAILABLE"
        detail = (
            f"{provider} · {model}"
            if connected and model
            else "Mock model host; responses are simulated."
            if mock and connected
            else error or "No local model profile is connected. Configure Ollama or LM Studio."
        )
        return ComponentStatus("resident_ai", label, kind, detail)

    def can_send(self, text: str) -> bool:
        value = text.strip()
        return bool(value) and len(value) <= self._max_chars

    def stream_reply(self, text: str, on_delta: Callable[[str], None]) -> dict[str, Any]:
        if not self._conversation_id:
            raise RuntimeError("no conversation is selected")
        if not self.can_send(text):
            raise ValueError(f"message must contain 1–{self._max_chars} characters")
        return self._provider.stream_conversation_message(
            self._conversation_id, text.strip(), on_delta
        )

    def cancel_generation(self) -> bool:
        if not self._conversation_id:
            return False
        return self._provider.cancel_conversation(self._conversation_id)

    def create_task(self, text: str, request_id: str | None = None) -> CommandResult:
        if not self.can_send(text):
            return CommandResult(
                request_id=request_id or uuid.uuid4().hex,
                accepted=False,
                simulated=False,
                message="Select a user message and enter a valid task objective.",
            )
        result = self._provider.submit_command(text.strip(), request_id or uuid.uuid4().hex)
        severity = Severity.INFO if result.accepted else Severity.WARNING
        self._console.append(severity, "resident_ai", result.message)
        return result

    @staticmethod
    def _field(value: object, name: str) -> str:
        item = value.get(name, "") if isinstance(value, dict) else getattr(value, name, "")
        return str(item or "")
