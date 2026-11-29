"""Conversation records shared by storage, Core, and the Workstation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class Conversation:
    conversation_id: str
    title: str
    created_at: str
    updated_at: str

    @classmethod
    def create(cls, title: str = "New conversation") -> Conversation:
        now = datetime.now(UTC).isoformat()
        return cls(str(uuid4()), title, now, now)


@dataclass(frozen=True, slots=True)
class ConversationMessage:
    message_id: str
    conversation_id: str
    role: str
    content: str
    created_at: str
    status: str = "complete"

    @classmethod
    def create(
        cls,
        conversation_id: str,
        role: str,
        content: str = "",
        *,
        status: str = "complete",
    ) -> ConversationMessage:
        return cls(
            str(uuid4()), conversation_id, role, content, datetime.now(UTC).isoformat(), status
        )
