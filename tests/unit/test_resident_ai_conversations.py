from __future__ import annotations

import threading

import pytest

from orion.conversations import ConversationManager, ConversationStore
from orion.models.host import MockModelHost
from orion.models.manager import ModelManager
from orion.models.profile import BaseModelRef, ModelProfile


class StreamingHost(MockModelHost):
    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def stream_chat(self, messages, *, on_delta, max_tokens=None, cancel_event=None):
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


def test_conversation_and_messages_survive_store_restart(tmp_path):
    store = ConversationStore(tmp_path / "conversations.db")
    conversation = ConversationManager(store, ModelManager()).create("saved")
    restarted = ConversationStore(tmp_path / "conversations.db")
    assert restarted.get(conversation.conversation_id).title == "saved"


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
