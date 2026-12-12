from __future__ import annotations

import threading

import pytest

from orion.conversations import ConversationManager, ConversationMessage, ConversationStore
from orion.models.host import MockModelHost
from orion.models.manager import ModelManager
from orion.models.profile import BaseModelRef, ModelProfile
from orion.models.routing import ModelCandidate, RoutingRequest


class StreamingHost(MockModelHost):
    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.messages: list[dict[str, str]] = []

    def stream_chat(self, messages, *, on_delta, max_tokens=None, cancel_event=None):
        self.messages = list(messages)
        self.started.set()
        self.release.wait(2)
        if cancel_event and cancel_event.is_set():
            return
        on_delta("reply")


def _manager(tmp_path):
    host = StreamingHost()
    model = ModelManager(host=host)
    profile = ModelProfile(
        profile_id="test", base_model=BaseModelRef(identity="mock", backend="mock")
    )
    model.register(profile)
    model.load_profile(profile)
    manager = ConversationManager(ConversationStore(tmp_path / "conversations.db"), model)
    return manager, host


def _one_turn(manager, host, text):
    conversation = manager.create()
    worker = threading.Thread(
        target=lambda: manager.respond(conversation.conversation_id, text, on_delta=lambda _: None)
    )
    worker.start()
    assert host.started.wait(1)
    host.release.set()
    worker.join(2)
    assert not worker.is_alive()
    return host.messages


def test_conversation_and_messages_survive_store_restart(tmp_path):
    store = ConversationStore(tmp_path / "conversations.db")
    conversation = ConversationManager(store, ModelManager()).create("saved")
    restarted = ConversationStore(tmp_path / "conversations.db")
    assert restarted.get(conversation.conversation_id).title == "saved"


def test_store_messages_window_keeps_only_the_most_recent(tmp_path):
    store = ConversationStore(tmp_path / "conversations.db")
    conversation = ConversationManager(store, ModelManager()).create()
    for index in range(10):
        store.add_message(
            ConversationMessage.create(conversation.conversation_id, "user", f"m{index}")
        )

    recent = store.messages(conversation.conversation_id, limit=3)

    assert [message.content for message in recent] == ["m7", "m8", "m9"]
    assert len(store.messages(conversation.conversation_id)) == 10


def test_chat_is_grounded_as_local_orion_without_action_claims(tmp_path):
    manager, host = _manager(tmp_path)

    messages = _one_turn(manager, host, "what gpu are you loaded on?")

    system = messages[0]
    assert system["role"] == "system"
    content = system["content"]
    assert "You are Orion" in content
    assert "running locally" in content
    assert "not a cloud service" in content
    # The active profile is named honestly and no GPU is invented.
    assert "mock" in content
    assert "GTX" not in content
    assert "cannot read, write, run or control anything" in content


def test_cancel_marks_partial_turn_without_global_host_cancel(tmp_path):
    manager, host = _manager(tmp_path)
    conversation = manager.create()
    errors = []

    def respond():
        try:
            manager.respond(conversation.conversation_id, "hello", on_delta=lambda _: None)
        except Exception as error:  # response should still be a normal cancelled turn
            errors.append(error)

    worker = threading.Thread(target=respond)
    worker.start()
    assert host.started.wait(1)
    assert manager.cancel(conversation.conversation_id)
    host.release.set()
    worker.join(2)
    assert not errors
    messages = manager.get(conversation.conversation_id)[1]
    assert messages[-1].status == "cancelled"
    assert messages[-1].content == ""


def test_concurrent_response_to_same_conversation_is_rejected(tmp_path):
    manager, host = _manager(tmp_path)
    conversation = manager.create()
    worker = threading.Thread(
        target=lambda: manager.respond(conversation.conversation_id, "one", on_delta=lambda _: None)
    )
    worker.start()
    assert host.started.wait(1)
    from orion.conversations.manager import ConversationBusyError

    with pytest.raises(ConversationBusyError):
        manager.respond(conversation.conversation_id, "two", on_delta=lambda _: None)
    host.release.set()
    worker.join(2)


def test_conversation_injects_recalled_rag_memories_and_omits_secrets(tmp_path):
    from orion.memory.manager import MemoryManager
    from orion.memory.models import MemorySensitivity
    from orion.memory.store import MemoryStore

    memory_manager = MemoryManager(MemoryStore(tmp_path / "mem.db"))
    memory_manager.create_memory(
        "User's preferred Python environment is .venv on Windows.",
        provenance="user-profile",
    )
    memory_manager.create_memory(
        "User's private recovery code is alpha-999.",
        sensitivity=MemorySensitivity.SECRET,
    )

    manager, host = _manager(tmp_path)
    manager.memory_manager = memory_manager

    sent = _one_turn(manager, host, "Which Python environment should I use?")
    system_prompt = sent[0]["content"]
    assert "Relevant recalled user memories" in system_prompt
    assert ".venv on Windows" in system_prompt
    assert "alpha-999" not in system_prompt



def test_conversation_routes_before_streaming_when_provider_supplies_candidates(tmp_path):
    manager, host = _manager(tmp_path)
    manager.routing_enabled = True
    manager.routing_provider = lambda input_tokens, output_tokens, task: (
        RoutingRequest(task=task, input_tokens=input_tokens, output_tokens=output_tokens),
        [
            ModelCandidate(
                profile_id="test",
                supported_tasks=frozenset({"general"}),
                max_context_tokens=4096,
                device="cpu",
                estimated_latency_ms=100,
                quality_score=0.8,
            )
        ],
    )

    _one_turn(manager, host, "Please debug this Python function and fix the bug.")

    decision = manager.model_manager.last_routing_decision
    assert decision is not None
    assert decision.selected_profile_id == "test"
    assert decision.is_routable is True
