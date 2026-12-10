"""Conversation orchestration over the configured ModelManager host."""

from __future__ import annotations

import threading
from collections.abc import Callable

from orion.conversations.models import Conversation, ConversationMessage
from orion.conversations.store import ConversationStore
from orion.models.errors import ModelLoadError
from orion.models.manager import ModelManager

DeltaCallback = Callable[[str], None]

# The character budget in ``_context`` remains authoritative; this only bounds
# how many rows are read from SQLite on each turn.
_HISTORY_WINDOW = 400


class ConversationBusyError(RuntimeError):
    """A response is already being generated for this conversation."""


class ConversationManager:
    def __init__(self, store: ConversationStore, model_manager: ModelManager) -> None:
        self.store = store
        self.model_manager = model_manager
        self._locks_guard = threading.Lock()
        self._generation_locks: dict[str, threading.Lock] = {}
        self._active_cancellations: dict[str, threading.Event] = {}

    def create(self, title: str = "New conversation") -> Conversation:
        conversation = Conversation.create(title[:120])
        self.store.create(conversation)
        return conversation

    def list(self) -> list[Conversation]:
        return self.store.list()

    def model_status(self) -> dict[str, object]:
        status = self.model_manager.status
        runtime = self.model_manager.runtime_info()
        profile = self.model_manager.active_profile
        health = self.model_manager.host.health_check()
        connected = (
            self.model_manager.is_ready
            and getattr(getattr(health, "status", None), "value", "") == "ok"
        )
        host_error = getattr(self.model_manager.host, "_last_error", None)
        return {
            "connected": connected,
            "mock": status.is_mock,
            "state": status.state.value,
            "provider": runtime.get("backend", "mock"),
            "model": "" if profile is None else profile.base_model.identity,
            "error": status.last_error
            or host_error
            or ("local model endpoint is not responding" if not connected else ""),
        }

    def get(self, conversation_id: str) -> tuple[Conversation, list[ConversationMessage]]:
        conversation = self.store.get(conversation_id)
        if conversation is None:
            raise KeyError("conversation not found")
        return conversation, self.store.messages(conversation_id)

    def cancel(self, conversation_id: str) -> bool:
        with self._locks_guard:
            event = self._active_cancellations.get(conversation_id)
        if event is None:
            return False
        event.set()
        return True

    def respond(
        self,
        conversation_id: str,
        text: str,
        *,
        on_delta: DeltaCallback,
        cancel_event: threading.Event | None = None,
    ) -> ConversationMessage:
        user_text = text.strip()
        if not user_text or len(user_text) > 20_000:
            raise ValueError("message must contain 1–20000 characters")
        lock = self._lock_for(conversation_id)
        if not lock.acquire(blocking=False):
            raise ConversationBusyError("a response is already being generated")
        event = cancel_event or threading.Event()
        with self._locks_guard:
            self._active_cancellations[conversation_id] = event
        assistant: ConversationMessage | None = None
        chunks: list[str] = []
        try:
            conversation = self.store.get(conversation_id)
            if conversation is None:
                raise KeyError("conversation not found")
            self.store.add_message(ConversationMessage.create(conversation_id, "user", user_text))
            assistant = ConversationMessage.create(conversation_id, "assistant", status="pending")
            self.store.add_message(assistant)
            if not self.model_manager.is_ready:
                raise ModelLoadError("no model profile is connected and ready")
            history = self.store.messages(conversation_id, limit=_HISTORY_WINDOW)
            messages = self._context(history, self.model_manager.active_profile.context_limit)
            messages.insert(0, {"role": "system", "content": self._system_prompt()})
            host = self.model_manager.host
            stream = getattr(host, "stream_chat", None)
            if callable(stream):
                stream(
                    messages,
                    on_delta=lambda part: (chunks.append(part), on_delta(part)),
                    max_tokens=self.model_manager.active_profile.generation_limit,
                    cancel_event=event,
                )
            else:
                answer = self.model_manager.generate(
                    self._render_prompt(messages),
                    max_tokens=self.model_manager.active_profile.generation_limit,
                    cancel_event=event,
                )
                chunks.append(answer)
                on_delta(answer)
            status = "cancelled" if event.is_set() else "complete"
            self.store.finish_message(assistant.message_id, content="".join(chunks), status=status)
            return ConversationMessage(
                assistant.message_id,
                conversation_id,
                "assistant",
                "".join(chunks),
                assistant.created_at,
                status,
            )
        except Exception:
            if assistant is not None:
                status = "cancelled" if event.is_set() else "failed"
                self.store.finish_message(
                    assistant.message_id, content="".join(chunks), status=status
                )
            raise
        finally:
            with self._locks_guard:
                self._active_cancellations.pop(conversation_id, None)
            lock.release()

    def _system_prompt(self) -> str:
        """Grounded identity: locally hosted, honest about what chat cannot do."""
        parts = [
            "You are Orion, a resident AI assistant running locally on the user's "
            "Windows PC inside the Orion Workstation application. You are not a cloud "
            "service: never claim to run on remote servers or to be unable to know "
            "anything about the local machine."
        ]
        profile = self.model_manager.active_profile
        base = getattr(profile, "base_model", None)
        model_id = str(getattr(base, "identity", "") or "")
        backend = str(getattr(base, "backend", "") or "")
        if model_id:
            served = f"You are served by the local model {model_id}"
            if backend:
                served += f" ({backend})"
            parts.append(
                served + " on this machine. If asked about specific hardware, "
                "say only what you can actually see; Orion reports GPU details in its "
                "System Monitor, not in the prompt."
            )
        parts.append(
            "Be clear and honest about uncertainty. You have no tools in this chat: you "
            "cannot read, write, run or control anything, and you must never say that you "
            "can. If the user asks for an action on their files or PC, tell them to create "
            "a task from their message in Orion's task pipeline, where registered "
            "capabilities run under existing permissions and approvals. You also cannot "
            "see this machine's hardware from here: never name a GPU model; say only that "
            "you run locally on this machine and cannot tell which device serves you. "
            "Orion's System Monitor shows the real hardware."
        )
        return " ".join(parts)

    def _lock_for(self, conversation_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._generation_locks.setdefault(conversation_id, threading.Lock())

    @staticmethod
    def _context(messages: list[ConversationMessage], context_limit: int) -> list[dict[str, str]]:
        context = [
            {"role": item.role, "content": item.content}
            for item in messages
            if item.status in {"complete", "cancelled"} and item.role in {"user", "assistant"}
        ]
        budget = max(2_000, min(context_limit * 4, 64_000))
        selected: list[dict[str, str]] = []
        used = 0
        for message in reversed(context):
            cost = len(message["content"])
            if used + cost > budget and selected:
                break
            selected.append(message)
            used += cost
        selected.reverse()
        return selected

    @staticmethod
    def _render_prompt(messages: list[dict[str, str]]) -> str:
        return "\n".join(f"{message['role'].upper()}: {message['content']}" for message in messages)
