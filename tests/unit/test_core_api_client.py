"""Typed loopback Core API client, resync, and remote-provider behaviour."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from orion.core.api import HOST, OrionApiServer
from orion.core.client import (
    CoreApiAuthError,
    CoreApiClient,
    CoreApiConfigError,
    CoreApiConflictError,
    CoreApiError,
    CoreApiTransportError,
    CoreApiUnavailableError,
    CoreApiValidationError,
    Snapshot,
)
from orion.core.events import EventStream
from orion.core.lifecycle import CoreLifecycleState
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.delegation.manager import DelegationManager
from orion.delegation.models import DelegationPayload
from orion.delegation.provider import MockDelegationProvider
from orion.experience.models import OutcomeClass, PrivacyState, QualityState
from orion.learning.connector import MockTrainerConnector
from orion.permissions.models import PermissionGrant
from orion.state.models import StatusKind
from orion.ui.core_state_provider import CoreStateProvider

TOKEN = "client-test-token"


@pytest.fixture()
def make_core(tmp_path: Path) -> Callable[[], OrionCore]:
    """Core factory with an isolated durable store; all instances are stopped."""
    created: list[OrionCore] = []

    def _make() -> OrionCore:
        core = OrionCore(
            token=TOKEN,
            host=HOST,
            port=0,
            services=build_default_services(db_path=tmp_path / "orion.db"),
        )
        core.start()
        created.append(core)
        return core

    yield _make
    for core in created:
        core.stop()


def _client(core: OrionCore, *, token: str = TOKEN) -> CoreApiClient:
    return CoreApiClient(f"http://{HOST}:{core.api.port}", token=token)


def _raw(core: OrionCore, path: str, *, token: str | None = TOKEN) -> tuple[int, dict]:
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"http://{HOST}:{core.api.port}{path}", headers=headers, method="GET")
    try:
        with urlopen(request, timeout=5.0) as response:
            return int(response.status), json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        return int(error.code), json.loads(error.read().decode("utf-8"))


# -- configuration and authentication -------------------------------------


def test_client_rejects_non_loopback_url() -> None:
    with pytest.raises(CoreApiConfigError):
        CoreApiClient("http://0.0.0.0:8765", token=TOKEN)
    with pytest.raises(CoreApiConfigError):
        CoreApiClient("https://127.0.0.1:8765", token=TOKEN)


def test_client_rejects_missing_or_embedded_token() -> None:
    with pytest.raises(CoreApiConfigError):
        CoreApiClient(f"http://{HOST}:8765", token="")
    with pytest.raises(CoreApiConfigError):
        CoreApiClient(f"http://user:pass@{HOST}:8765", token=TOKEN)


def test_remote_resident_ai_conversation_stream_round_trip(make_core) -> None:
    core = make_core()
    client = _client(core)
    conversation = client.create_conversation("Remote chat")
    received: list[str] = []
    # With no model configured the real standby host fails closed instead of
    # returning fabricated chat text.
    with pytest.raises(CoreApiUnavailableError):
        client.stream_conversation_message(
            conversation.conversation_id, "hello", on_delta=received.append
        )
    assert received == []
    assert client.resident_ai_status()["mock"] is False


def test_api_server_rejects_non_loopback_bind() -> None:
    with pytest.raises(ValueError, match="loopback"):
        OrionApiServer(("0.0.0.0", 0), token=TOKEN)


def test_wrong_bearer_token_is_rejected(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    client = _client(core, token="wrong-token")
    with pytest.raises(CoreApiAuthError) as raised:
        client.snapshot()
    assert raised.value.status == 401


def test_unauthorized_snapshot_without_client_token(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    status, payload = _raw(core, "/snapshot", token=None)
    assert status == 401
    assert payload["error"] == "unauthorized"


# -- validation ------------------------------------------------------------


def test_client_validates_requests_before_sending(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    client = _client(core)
    with pytest.raises(CoreApiValidationError):
        client.submit_objective("   ", request_id="req-empty")
    with pytest.raises(CoreApiValidationError):
        client.events(after=-1)
    with pytest.raises(CoreApiValidationError):
        client.events(limit=10_000)


def test_server_validates_event_cursor_query(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    status, payload = _raw(core, "/events?after=abc")
    assert status == 400
    assert payload["error"] == "invalid_query"


def test_shell_endpoint_does_not_exist(make_core: Callable[[], OrionCore]) -> None:
    core = make_core()
    status, _payload = _raw(core, "/shell")
    assert status == 404


# -- authoritative state and event resync ---------------------------------


def test_snapshot_is_authoritative_and_events_are_real(
    make_core: Callable[[], OrionCore],
) -> None:
    core = make_core()
    client = _client(core)

    snapshot: Snapshot = client.snapshot()
    assert snapshot.state == CoreLifecycleState.READY.value
    assert snapshot.agent_mock is False
    assert snapshot.model_mock is False
    assert snapshot.model_display_state
    assert snapshot.tasks == ()
    # Only Core's real startup event exists initially; nothing is fabricated.
    baseline = snapshot.event_cursor
    assert [event.type for event in client.events(after=0).events] == ["core.started"]
    assert client.events(after=baseline).events == ()

    published = core.publish("task.updated", {"task_id": "t-1", "state": "running"})
    page = client.events(after=baseline)
    assert [event.sequence for event in page.events] == [published.sequence]
    assert page.events[0].event_id == published.event_id
    assert page.events[0].payload["task_id"] == "t-1"
    assert page.gap is False
    assert client.events(after=published.sequence).events == ()


def test_snapshot_carries_the_enforced_autonomy_mode(make_core) -> None:
    core = make_core()
    client = _client(core)

    assert client.snapshot().autonomy == "supervised"

    provider = CoreStateProvider(client=client)
    provider.start()
    try:
        assert provider.autonomy_mode() == "supervised"
    finally:
        provider.stop()


def test_permission_gateway_is_fully_available_remotely(make_core) -> None:
    core = make_core()
    client = _client(core)
    provider = CoreStateProvider(client=client)
    gateway = provider.permission_gateway

    state = client.permissions_state()
    assert state["mode"] == "supervised"
    assert state["paused"] is False
    assert gateway.mode == "supervised"
    assert gateway.paused is False

    approval = core.services.permission_gateway.request_approval(
        capability_id="fs.read_text_file", resource=str(Path.cwd() / "note.txt")
    )
    rows = gateway.list_approvals()
    assert any(row.approval_id == approval.approval_id for row in rows)
    assert client.audit_records(limit=10)

    approved = gateway.approve(approval.approval_id)
    assert approved.status.value == "approved"
    with pytest.raises(CoreApiConflictError):
        client.approve_permission(approval.approval_id)
    with pytest.raises(CoreApiError) as missing:
        client.approve_permission("does-not-exist")
    assert missing.value.status == 404

    granted = core.services.permission_gateway.add_grant(
        PermissionGrant(capability_id="fs.read_text_file", action="read", resource="*")
    )
    assert any(item.grant_id == granted.grant_id for item in gateway.list_grants())
    assert gateway.revoke_grant(granted.grant_id) is True
    revoked = next(item for item in gateway.list_grants() if item.grant_id == granted.grant_id)
    assert revoked.revoked is True
    assert revoked.is_active() is False

    from orion.ui.viewmodels.approvals_vm import ApprovalsViewModel

    view_model = ApprovalsViewModel.from_provider(provider)
    snapshot = view_model.snapshot()
    assert snapshot.available is True
    assert snapshot.mode == "supervised"
    assert any(row.approval_id == approval.approval_id for row in snapshot.approvals)


def test_permission_audit_query_is_bounded(make_core) -> None:
    core = make_core()
    client = _client(core)

    with pytest.raises(CoreApiValidationError):
        client.audit_records(limit=0)
    status, _payload = _raw(core, "/permissions/audit?limit=abc")
    assert status == 400


def test_autonomy_policy_round_trips_through_the_api(make_core) -> None:
    core = make_core()
    client = _client(core)

    assert client.permissions_state()["policy"] is None

    updated = client.set_permissions_policy(
        {"level": "limited", "max_task_budget": 9, "max_execution_duration_seconds": 120}
    )
    assert updated["policy"]["level"] == "limited"
    assert updated["mode"] == "supervised"
    assert updated["policy"]["display"].startswith("Autonomy Level")
    assert core.services.task_manager.autonomy_policy.max_task_budget == 9

    # The policy is durable, not just held in this client's Core memory.
    assert _client(core).permissions_state()["policy"]["level"] == "limited"
    assert "Limited (Level 2)" in _client(core).snapshot().autonomy_policy

    with pytest.raises(CoreApiValidationError):
        client.set_permissions_policy({"level": "banana"})


def test_learning_state_and_run_lifecycle_are_available_remotely(make_core) -> None:
    core = make_core()
    client = _client(core)

    state = client.learning_state()
    assert state["trainer_available"] is False
    assert state["trainer_state"] == "UNAVAILABLE"
    assert client.learning_datasets() == ()
    assert client.learning_runs() == ()

    # An explicitly injected mock trainer makes the pipeline exercisable.
    core.services.learning_manager.connector = MockTrainerConnector()
    recorder = core.services.experience_recorder
    for index in range(2):
        experience = recorder.capture_experience(
            objective_id=f"objective-{index}",
            task_id=f"task-{index}",
            outcome=OutcomeClass.SUCCESS,
        )
        recorder.review_privacy(experience.experience_id, PrivacyState.APPROVED)
        recorder.review_quality(experience.experience_id, QualityState.APPROVED)

    dataset = core.services.learning_manager.build_dataset(recorder.list_experiences())
    run = core.services.learning_manager.submit_training(dataset)

    assert len(client.learning_experiences()) == 2
    datasets = client.learning_datasets()
    assert datasets[0]["dataset_id"] == dataset.dataset_id
    assert datasets[0]["train_count"] == len(dataset.train_ids)
    runs = client.learning_runs()
    assert runs[0]["run_id"] == run.run_id

    refreshed = client.learning_run(run.run_id)
    assert refreshed["status"] == "completed"
    cancelled = client.cancel_learning_run(run.run_id)
    assert cancelled["status"] == "cancelled"

    with pytest.raises(CoreApiError) as missing:
        client.learning_run("does-not-exist")
    assert missing.value.status == 404


def test_voice_state_and_push_to_talk_are_available_remotely(make_core) -> None:
    from orion.voice.manager import VoiceManager
    from orion.voice.models import VoiceSettings
    from orion.voice.providers import MockSTTProvider, MockTTSProvider

    core = make_core()
    client = _client(core)
    submitted: list[str] = []
    core.services.voice_manager = VoiceManager(
        stt=MockSTTProvider(transcript="hello from voice"),
        tts=MockTTSProvider(),
        settings=VoiceSettings(mic_enabled=True, push_to_talk_enabled=True),
        message_callback=submitted.append,
    )

    state = client.voice_state()
    assert state["available"] is True
    assert state["providers"]["stt"]["is_mock"] is True
    assert state["providers"]["tts"]["is_mock"] is True
    assert state["health"]["stt"] is True

    started = client.voice_push_to_talk_start()
    assert started["started"] is True
    stopped = client.voice_push_to_talk_stop()
    assert stopped["transcript"]["text"] == "hello from voice"

    result = client.voice_submit_transcription(stopped["transcript"])
    assert result["submitted"] is True
    assert submitted == ["hello from voice"]

    assert client.voice_stop_speaking()["stopped"] is True
    with pytest.raises(CoreApiValidationError):
        client.voice_submit_transcription({"text": ""})


def test_delegation_state_and_lifecycle_are_available_remotely(make_core) -> None:
    core = make_core()
    client = _client(core)
    core.services.delegation_manager = DelegationManager(provider=MockDelegationProvider())

    state = client.delegation_state()
    assert state["available"] is True
    assert state["provider"]["is_mock"] is True
    assert state["task_count"] == 0
    assert client.delegation_tasks() == ()

    submitted = client.submit_delegation(
        {
            "objective": "summarise the repository",
            "scope": "read",
            "allowed_workspace": str(Path.cwd()),
        }
    )
    task_id = submitted["task_id"]
    assert submitted["status"] == "completed"
    assert len(client.delegation_tasks()) == 1
    assert client.delegation_task(task_id)["status"] == "completed"
    assert client.verify_delegation_task(task_id)["verified"] is True
    assert client.cancel_delegation_task(task_id)["status"] == "cancelled"

    with pytest.raises(CoreApiError) as missing:
        client.delegation_task("does-not-exist")
    assert missing.value.status == 404


def test_delegation_submission_is_permission_gated_remotely(make_core) -> None:
    core = make_core()
    client = _client(core)

    # The default real provider inherits the Core gateway; supervised mode
    # requires an approval for an external transfer instead of running it.
    with pytest.raises(CoreApiError) as denied:
        client.submit_delegation({"objective": "do work", "allowed_workspace": str(Path.cwd())})
    assert denied.value.status == 409
    assert denied.value.code == "delegation_permission_denied"

    with pytest.raises(CoreApiValidationError):
        client.submit_delegation({"objective": ""})


def test_delegation_submission_consumes_an_approval_remotely(make_core) -> None:
    from orion.delegation.provider_real import RealDelegationProvider

    core = make_core()
    client = _client(core)
    gateway = core.services.permission_gateway
    provider = RealDelegationProvider(
        transport=lambda _request: {
            "provider_task_id": "provider-1",
            "status": "completed",
            "result": {"summary": "ok"},
            "artifacts": ["artifact.py"],
        },
        gateway=gateway,
    )
    core.services.delegation_manager = DelegationManager(provider=provider)
    payload = DelegationPayload(objective="do work", allowed_workspace=str(Path.cwd()))
    approval = provider.request_approval(payload)
    gateway.approve(approval.approval_id)

    task = client.submit_delegation(
        {"objective": payload.objective, "allowed_workspace": payload.allowed_workspace},
        approval_id=approval.approval_id,
    )

    assert task["status"] == "completed"
    assert task["artifacts"] == ["artifact.py"]


def test_gaming_state_and_episodes_are_available_remotely(make_core) -> None:
    from orion.gaming.manager import GamingManager

    core = make_core()
    client = _client(core)
    manager = GamingManager(selected_window="Test Game")
    manager.start_capture()
    manager.set_foreground("Test Game")
    episode = manager.create_episode(task_id="task-1")
    manager.finish_episode(episode.episode_id, {"win": True}, reward=1.5)
    core.services.gaming_manager = manager

    state = client.gaming_state()
    assert state["selected_window"] == "Test Game"
    assert state["foreground_window"] == "Test Game"
    assert state["capture_state"] == "active"
    assert state["actions_allowed"] is True
    assert state["episode_count"] == 1

    episodes = client.gaming_episodes()
    assert episodes[0]["episode_id"] == episode.episode_id
    assert episodes[0]["reward"] == 1.5
    assert episodes[0]["success_metrics"] == {"win": True}

    detail = client.gaming_episode(episode.episode_id)
    assert detail["observation_count"] == 0
    assert detail["action_count"] == 0

    with pytest.raises(CoreApiError) as missing:
        client.gaming_episode("does-not-exist")
    assert missing.value.status == 404


def test_event_pages_resume_from_cursor_without_duplicates(
    make_core: Callable[[], OrionCore],
) -> None:
    core = make_core()
    client = _client(core)
    cursor = _client(core).snapshot().event_cursor
    published = [core.publish("task.updated", {"task_id": f"t-{i}"}) for i in range(3)]

    seen: list[str] = []
    for _ in range(3):
        page = client.events(after=cursor, limit=1)
        seen.extend(event.event_id for event in page.events)
        cursor = page.next_cursor
    assert seen == [event.event_id for event in published]
    assert cursor == published[-1].sequence


def test_event_gap_is_reported_instead_of_invented() -> None:
    stream = EventStream(history_limit=2)
    stream.publish("a", {})
    stream.publish("b", {})
    stream.publish("c", {})
    page = stream.since(after=0, limit=10)
    assert page.gap is True
    assert [event.sequence for event in page.events] == [2, 3]


def test_idempotency_reuses_task_and_rejects_conflicting_payload(
    make_core: Callable[[], OrionCore],
) -> None:
    core = make_core()
    client = _client(core)
    first = client.submit_objective("echo hello", request_id="req-idem")
    retry = client.submit_objective("echo hello", request_id="req-idem")

    assert retry.task_id == first.task_id
    assert len(client.snapshot().tasks) == 1
    with pytest.raises(CoreApiConflictError):
        client.submit_objective("echo different", request_id="req-idem")


def test_core_restart_preserves_authoritative_task_and_does_not_replay_events(
    tmp_path: Path,
) -> None:
    def _start() -> OrionCore:
        core = OrionCore(
            token=TOKEN,
            host=HOST,
            port=0,
            services=build_default_services(db_path=tmp_path / "orion.db"),
        )
        core.start()
        return core

    first = _start()
    try:
        client = _client(first)
        task = client.submit_objective("echo durable", request_id="req-restart")
        deadline = time.monotonic() + 3
        while task.state != "awaiting_approval":
            assert time.monotonic() < deadline
            time.sleep(0.01)
            task = client.objective_tasks(task.task_id)[0]
        client.approve_task(task.task_id, task.plan_hash, request_id="approve-restart")
        deadline = time.monotonic() + 3
        while task.state != "completed":
            assert time.monotonic() < deadline
            time.sleep(0.01)
            task = client.objective_tasks(task.task_id)[0]
        first.stop()
    finally:
        first.stop()

    restarted = _start()
    try:
        fresh_client = _client(restarted)
        snapshot = fresh_client.snapshot()
        assert [record.task_id for record in snapshot.tasks] == [task.task_id]
        assert snapshot.tasks[0].state == "completed"
        # A new Core process has a fresh event stream; no historical events are
        # replayed as if they had just happened.
        assert [event.type for event in fresh_client.events(after=0).events] == ["core.started"]
    finally:
        restarted.stop()


# -- remote provider -------------------------------------------------------


def test_remote_provider_keeps_task_state_authoritative_across_ui_disconnect(
    make_core: Callable[[], OrionCore],
) -> None:
    core = make_core()
    first_ui = CoreStateProvider(client=_client(core))
    first_ui.start()
    try:
        result = first_ui.submit_command("echo hello", "req-ui-1")
        assert result.accepted is True
        assert result.simulated is False
        before = first_ui.snapshot()
        assert before.agent.kind is StatusKind.OPERATIONAL
        assert len(before.tasks) == 1
        task_id = before.tasks[0].task_id
        deadline = time.monotonic() + 3
        while before.tasks[0].state.value == "created":
            assert time.monotonic() < deadline
            time.sleep(0.01)
            before = first_ui.snapshot()
        assert before.tasks[0].state.value == "awaiting_approval"
    finally:
        # UI disconnect: only the client closes; Core keeps running and owning
        # the durable task.
        first_ui.stop()

    assert core.state is CoreLifecycleState.READY
    assert core.api.listening is True
    authoritative = _client(core).snapshot()
    assert [task.task_id for task in authoritative.tasks] == [task_id]

    second_ui = CoreStateProvider(client=_client(core))
    second_ui.start()
    try:
        after = second_ui.snapshot()
        assert [task.task_id for task in after.tasks] == [task_id]
        assert after.tasks[0].state.value == "awaiting_approval"
        approved = second_ui.approve_task(task_id, after.tasks[0].plan_hash)
        assert approved.state in {"running", "planned"}

        published = core.publish("objective.submitted", {"task_id": task_id})
        resumed = second_ui.snapshot()
        assert any(record.event_id == published.event_id for record in resumed.events)
    finally:
        second_ui.stop()


def test_remote_provider_does_not_own_core_services(
    make_core: Callable[[], OrionCore],
) -> None:
    core = make_core()
    provider = CoreStateProvider(client=_client(core))
    with pytest.raises(RuntimeError):
        _ = provider.services
    provider.start()
    try:
        provider.submit_command("echo hello", "req-ui-2")
    finally:
        provider.stop()
    assert core.state is CoreLifecycleState.READY


def test_remote_provider_fails_closed_when_core_is_unavailable() -> None:
    client = CoreApiClient(f"http://{HOST}:1", token=TOKEN)
    provider = CoreStateProvider(client=client)
    with pytest.raises(CoreApiTransportError):
        provider.start()
    client.close()
