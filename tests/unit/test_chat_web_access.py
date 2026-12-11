"""Tests for explicit, user-confirmed web access in Resident AI chat."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from orion.capabilities.models import IdempotencyClass
from orion.conversations import ConversationManager, ConversationStore
from orion.conversations.task_proposal import (
    TASK_CONFIRM_SUFFIX,
    detect_task_proposal,
    format_task_context,
)
from orion.conversations.web_access import (
    detect_web_request,
    format_web_context,
    is_affirmative,
    is_negative,
)
from orion.models.host import MockModelHost
from orion.models.manager import ModelManager
from orion.models.profile import BaseModelRef, ModelProfile


class _Host(MockModelHost):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[dict[str, str]] = []

    def stream_chat(self, messages, *, on_delta, max_tokens=None, cancel_event=None):
        self.messages = list(messages)
        on_delta("reply")


class _FakeExecutor:
    def __init__(self) -> None:
        self.registry = SimpleNamespace(get=self._get)
        self.prepared: list[object] = []
        self.executed: list[object] = []

    @staticmethod
    def _get(capability_id: str):
        idempotency = (
            IdempotencyClass.NON_IDEMPOTENT
            if capability_id == "desktop.notify"
            else IdempotencyClass.READ_ONLY
        )
        return SimpleNamespace(
            capability_id=capability_id,
            available=True,
            idempotency=idempotency,
        )

    def prepare_plan_approvals(self, step):
        self.prepared.append(step)
        return ["approval-1"]

    def execute(self, step):
        self.executed.append(step)
        if step.capability_id == "web.search":
            output = {
                "query": step.input["query"],
                "results": [
                    {"title": "Docs", "url": "https://example.com/docs", "snippet": "Summary"}
                ],
                "result_count": 1,
            }
        else:
            output = {"entries": ["a.txt", "b.txt"], "capability": step.capability_id}
        return {"success": True, "output": output}


def _manager(tmp_path, capability_executor=None, task_agent=None):
    host = _Host()
    model = ModelManager(host=host)
    profile = ModelProfile(
        profile_id="test", base_model=BaseModelRef(identity="mock", backend="mock")
    )
    model.register(profile)
    model.load_profile(profile)
    manager = ConversationManager(
        ConversationStore(tmp_path / "conversations.db"),
        model,
        capability_executor=capability_executor,
        task_agent=task_agent,
    )
    return manager, host


@pytest.mark.parametrize(
    ("text", "capability", "key", "value"),
    [
        (
            "search the web for python 3.12 release notes",
            "web.search",
            "query",
            "python 3.12 release notes",
        ),
        ("please web search for pyside6 docs", "web.search", "query", "pyside6 docs"),
        ("look up pytest docs online", "web.search", "query", "pytest docs"),
        ("fetch https://example.com/page.", "web.fetch", "url", "https://example.com/page"),
    ],
)
def test_explicit_web_requests_are_detected(
    text: str, capability: str, key: str, value: str
) -> None:
    request = detect_web_request(text)
    assert request is not None
    assert request.capability_id == capability
    assert request.arguments[key] == value


@pytest.mark.parametrize(
    "text",
    [
        "the web is interesting",
        "I use the internet every day",
        "tell me about web search",
    ],
)
def test_passing_mentions_do_not_trigger_web_access(text: str) -> None:
    assert detect_web_request(text) is None


def test_confirmation_words_are_strict() -> None:
    assert is_affirmative("Yes!")
    assert is_affirmative(" ok ")
    assert is_negative("No.")
    assert not is_affirmative("yes, but also delete my files")
    assert not is_negative("no idea what you mean")


def test_web_context_is_labelled_and_bounded() -> None:
    search = format_web_context(
        "web.search",
        {"query": "q", "results": [{"title": "T", "url": "https://e.com", "snippet": "S"}]},
    )
    assert 'Web search results for "q"' in search
    assert "https://e.com" in search

    fetch = format_web_context(
        "web.fetch",
        {"url": "https://e.com", "status_code": 200, "content": "x" * 10_000, "truncated": True},
    )
    assert "Web page https://e.com (HTTP 200) (truncated)" in fetch
    assert len(fetch) <= 3_000


def test_web_request_requires_confirmation_before_execution(tmp_path) -> None:
    executor = _FakeExecutor()
    manager, host = _manager(tmp_path, capability_executor=executor)
    conversation = manager.create()
    cid = conversation.conversation_id

    first = manager.respond(cid, "search the web for python release notes", on_delta=lambda _: None)

    assert executor.executed == []
    assert host.messages == []
    assert "yes" in first.content.lower()
    assert "search the web for" in first.content

    second = manager.respond(cid, "yes", on_delta=lambda _: None)

    assert len(executor.executed) == 1
    assert executor.prepared[0].capability_id == "web.search"
    assert second.content == "reply"
    system = host.messages[0]
    assert system["role"] == "system"
    assert "Web search results" in system["content"]
    assert "https://example.com/docs" in system["content"]


def test_web_request_can_be_cancelled(tmp_path) -> None:
    executor = _FakeExecutor()
    manager, host = _manager(tmp_path, capability_executor=executor)
    conversation = manager.create()
    cid = conversation.conversation_id

    manager.respond(cid, "fetch https://example.com", on_delta=lambda _: None)
    reply = manager.respond(cid, "no", on_delta=lambda _: None)

    assert executor.executed == []
    assert host.messages == []
    assert "won't access the web" in reply.content


def test_web_request_is_not_proposed_without_an_executor(tmp_path) -> None:
    manager, host = _manager(tmp_path)
    conversation = manager.create()

    message = manager.respond(
        conversation.conversation_id,
        "search the web for python",
        on_delta=lambda _: None,
    )

    assert message.content == "reply"
    assert host.messages
    assert "Web search results" not in host.messages[0]["content"]


def test_expired_pending_web_request_is_not_executed(tmp_path) -> None:
    executor = _FakeExecutor()
    manager, host = _manager(tmp_path, capability_executor=executor)
    cid = manager.create().conversation_id

    manager.respond(cid, "search the web for python", on_delta=lambda _: None)
    # Age the pending request past its confirmation deadline.
    request, _deadline = manager._pending_web[cid]
    manager._pending_web[cid] = (request, 0.0)

    reply = manager.respond(cid, "yes", on_delta=lambda _: None)

    assert executor.executed == []
    assert host.messages == []
    assert "expired" in reply.content


def test_failed_web_request_is_reported_to_the_next_model_turn(tmp_path) -> None:
    class _FailingExecutor(_FakeExecutor):
        def execute(self, step):
            self.executed.append(step)
            return {"success": False, "error": "permission denied by gateway"}

    executor = _FailingExecutor()
    manager, host = _manager(tmp_path, capability_executor=executor)
    cid = manager.create().conversation_id

    manager.respond(cid, "search the web for python", on_delta=lambda _: None)
    failure = manager.respond(cid, "yes", on_delta=lambda _: None)
    assert "couldn't complete" in failure.content

    manager.respond(cid, "why did that fail?", on_delta=lambda _: None)

    system = host.messages[0]["content"]
    assert "permission denied by gateway" in system
    assert "never invent a cause" in system


def test_task_request_requires_confirmation_and_returns_result(tmp_path) -> None:
    executor = _FakeExecutor()
    manager, host = _manager(tmp_path, capability_executor=executor)
    cid = manager.create().conversation_id

    first = manager.respond(cid, "list files", on_delta=lambda _: None)
    assert executor.executed == []
    assert TASK_CONFIRM_SUFFIX in first.content

    second = manager.respond(cid, "yes", on_delta=lambda _: None)

    assert len(executor.executed) == 1
    assert executor.executed[0].capability_id == "fs.list_directory"
    assert second.content == "reply"
    assert "fs.list_directory returned" in host.messages[0]["content"]


def test_non_read_only_capability_is_proposed_for_the_pipeline() -> None:
    class _WriteRegistry:
        def get(self, capability_id):
            return SimpleNamespace(
                capability_id=capability_id,
                available=True,
                idempotency=IdempotencyClass.NON_IDEMPOTENT,
            )

    proposal = detect_task_proposal("list files", _WriteRegistry())

    assert proposal is not None
    assert proposal.capability_id == "fs.list_directory"
    assert proposal.read_only is False


def test_task_context_is_bounded() -> None:
    text = format_task_context([("files.list", "x" * 5000)])
    assert len(text) <= 2_000


class _FakePipelineAgent:
    def __init__(self) -> None:
        self._task = SimpleNamespace(
            task_id="task-1",
            state=SimpleNamespace(value="awaiting_approval"),
            steps=(),
        )
        self.task_manager = SimpleNamespace(
            begin_proposal=lambda task_id: None,
            get_task=lambda task_id: self._task,
        )
        self.calls: list[tuple] = []

    def accept_objective(self, request):
        self.calls.append(("accept", request))
        return SimpleNamespace(task_id="task-1")

    def propose_claimed_task(self, task_id):
        self.calls.append(("propose", task_id))
        step = SimpleNamespace(
            capability_id="desktop.notify",
            input={"title": "Orion", "message": "tests passed"},
            risk="low",
        )
        return SimpleNamespace(
            task_id=task_id,
            state=SimpleNamespace(value="awaiting_approval"),
            plan_hash="digest-1",
            steps=(step,),
            result_summary="",
        )

    def approve_plan(self, task_id, plan_hash):
        self.calls.append(("approve", task_id, plan_hash))

    def run_task(self, task_id):
        self.calls.append(("run", task_id))
        step = SimpleNamespace(capability_id="desktop.notify", output={"delivered": True})
        self._task = SimpleNamespace(
            task_id=task_id,
            state=SimpleNamespace(value="completed"),
            result_summary="notification delivered",
            steps=(step,),
        )
        return self._task

    def reject_plan(self, task_id):
        self.calls.append(("reject", task_id))


def test_side_effecting_task_is_proposed_then_run_through_the_pipeline(tmp_path) -> None:
    executor = _FakeExecutor()
    agent = _FakePipelineAgent()
    manager, host = _manager(tmp_path, capability_executor=executor, task_agent=agent)
    cid = manager.create().conversation_id

    first = manager.respond(cid, "notify me that tests passed", on_delta=lambda _: None)

    assert "Proposed task plan:" in first.content
    assert "desktop.notify" in first.content
    assert not any(call[0] == "run" for call in agent.calls)

    deltas: list[str] = []
    second = manager.respond(cid, "yes", on_delta=deltas.append)

    assert ("approve", "task-1", "digest-1") in agent.calls
    assert ("run", "task-1") in agent.calls
    assert second.content == "reply"
    assert "desktop.notify returned" in host.messages[0]["content"]
    # Progress is streamed to the UI while the pipeline runs.
    assert any("plan approved" in delta for delta in deltas)
    assert any("Task task-1: completed" in delta for delta in deltas)


def test_side_effecting_task_can_be_rejected(tmp_path) -> None:
    executor = _FakeExecutor()
    agent = _FakePipelineAgent()
    manager, _host = _manager(tmp_path, capability_executor=executor, task_agent=agent)
    cid = manager.create().conversation_id

    manager.respond(cid, "notify me that tests passed", on_delta=lambda _: None)
    reply = manager.respond(cid, "no", on_delta=lambda _: None)

    assert ("reject", "task-1") in agent.calls
    assert not any(call[0] == "run" for call in agent.calls)
    assert "won't run" in reply.content
