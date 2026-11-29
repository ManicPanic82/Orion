"""Security regressions for workspace-scoped filesystem capabilities."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from orion.agent.models import PlannedStep
from orion.capabilities.filesystem import (
    MAX_FILE_BYTES,
    WorkspaceAccessError,
    WorkspaceCapabilities,
)
from orion.config.providers import FilesystemProviderConfig, ProviderConfiguration
from orion.core.client import CoreApiClient
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.tasks.manager import TaskApprovalRequired, TaskIsTerminal
from orion.tasks.models import TaskState


def _workspace(tmp_path: Path) -> tuple[Path, WorkspaceCapabilities]:
    root = tmp_path / "workspace"
    root.mkdir()
    return root, WorkspaceCapabilities((root,))


def test_list_metadata_read_and_search_are_real_and_bounded(tmp_path: Path) -> None:
    root, access = _workspace(tmp_path)
    folder = root / "docs"
    folder.mkdir()
    sample = folder / "notes.md"
    sample.write_text("alpha line\napi_key = 'secret-value'\nomega line\n", encoding="utf-8")

    listing = access.list_directory({"path": "docs"})
    assert listing["entries"][0]["name"] == "notes.md"
    metadata = access.file_metadata({"path": "docs/notes.md"})
    assert metadata["type"] == "file"
    assert metadata["size_bytes"] == sample.stat().st_size
    content = access.read_text({"path": "docs/notes.md"})
    assert "alpha line" in content["content"]
    assert "secret-value" not in content["content"]
    assert content["redaction_applied"] is True
    result = access.search_text({"path": ".", "query": "line", "max_results": 1})
    assert len(result["matches"]) == 1
    assert result["truncated"] is True


def test_paths_outside_roots_parent_traversal_and_sensitive_files_fail_closed(
    tmp_path: Path,
) -> None:
    root, access = _workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("do not read", encoding="utf-8")
    (root / ".env").write_text("SECRET=abc", encoding="utf-8")
    with pytest.raises(WorkspaceAccessError):
        access.read_text({"path": str(outside)})
    with pytest.raises(WorkspaceAccessError):
        access.list_directory({"path": "../"})
    with pytest.raises(WorkspaceAccessError, match="sensitive"):
        access.read_text({"path": ".env"})


def test_symlink_and_junction_escape_are_rejected(tmp_path: Path) -> None:
    root, access = _workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = root / "linked.txt"
    junction = root / "linked-dir"

    try:
        link.symlink_to(outside / "secret.txt")
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"file symlinks unavailable in this Windows environment: {error}")
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip(f"directory junction unavailable in this Windows environment: {result.stderr}")
    with pytest.raises(WorkspaceAccessError):
        access.read_text({"path": "linked.txt"})
    with pytest.raises(WorkspaceAccessError):
        access.list_directory({"path": "linked-dir"})
    with pytest.raises(WorkspaceAccessError):
        access.create_text_file({"path": "linked.txt", "content": "no link write"})
    with pytest.raises(WorkspaceAccessError):
        access.create_directory({"path": "linked-dir/created"})


def test_file_type_and_size_limits_are_enforced(tmp_path: Path) -> None:
    root, access = _workspace(tmp_path)
    binary = root / "image.png"
    binary.write_bytes(b"\x89PNG\x00payload")
    oversized = root / "big.txt"
    oversized.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    with pytest.raises(WorkspaceAccessError, match="supported"):
        access.read_text({"path": "image.png"})
    with pytest.raises(WorkspaceAccessError, match="byte read limit"):
        access.read_text({"path": "big.txt"})


def test_directory_listing_caps_results_and_checks_cancellation(tmp_path: Path) -> None:
    root, access = _workspace(tmp_path)
    for index in range(205):
        (root / f"file-{index:03}.txt").write_text("x", encoding="utf-8")
    listed = access.list_directory({"path": "."})
    assert len(listed["entries"]) == 200
    assert listed["truncated"] is True
    cancelled = threading.Event()
    cancelled.set()
    result = access.list_directory({"path": "."}, cancel_event=cancelled)
    assert result["cancelled"] is True


class _FilesystemPlanner:
    is_mock = True

    def __init__(self, step=None):
        self.step = step

    def plan(self, _objective, _available):
        if self.step is not None:
            return [self.step]
        return [
            PlannedStep(
                capability_id="fs.read_text",
                input={"path": "sample.txt"},
                expected_outcome="read the approved workspace text file",
                idempotency="read_only",
            )
        ]


def _write_services(tmp_path: Path, step: PlannedStep):
    root = tmp_path / "workspace"
    root.mkdir()
    planner = _FilesystemPlanner(step)
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        planner=planner,
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    task = services.agent.accept_objective("perform the reviewed workspace change")
    task = services.agent.propose_claimed_task(task.task_id)
    return root, services, task


def _close_services(services) -> None:
    store = services.workflow_manager._store
    if store is not None:
        store.close()


def test_approved_read_records_redacted_durable_audit_and_experience(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "sample.txt").write_text("approved content", encoding="utf-8")
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        planner=_FilesystemPlanner(),
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    task = services.agent.submit_and_create_task("read sample.txt")
    services.agent.approve_plan(task.task_id, task.plan_hash)
    completed = services.agent.run_task(task.task_id)
    assert completed.state is TaskState.COMPLETED
    assert completed.steps[0].output["content"] == "approved content"
    events = [
        item
        for item in services.permission_gateway.audit_trail()
        if item.task_id == task.task_id and item.decision == "execution_event"
    ]
    assert [item.outcome for item in events] == ["started", "succeeded"]
    assert all("approved content" not in json.dumps(item.as_dict()) for item in events)
    experience = services.experience_recorder.list_experiences()[0]
    assert experience.actions[0].observed_result == {"redacted": True}
    assert "approved content" not in json.dumps(experience.as_dict())


def test_remote_core_returns_real_capability_result_after_plan_approval(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "sample.txt").write_text("remote result", encoding="utf-8")
    token = "filesystem-test-token"
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        planner=_FilesystemPlanner(),
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    core = OrionCore(token=token, port=0, services=services)
    core.start()
    client = CoreApiClient(f"http://127.0.0.1:{core.api.port}", token=token)
    try:
        task = client.submit_objective("read sample.txt", request_id="remote-read")
        deadline = time.monotonic() + 5
        while task.state == TaskState.CREATED.value:
            assert time.monotonic() < deadline
            time.sleep(0.01)
            task = client.objective_tasks(task.task_id)[0]
        assert task.state == TaskState.AWAITING_APPROVAL.value
        client.approve_task(task.task_id, task.plan_hash, request_id="remote-approve")
        deadline = time.monotonic() + 5
        while task.state not in {TaskState.COMPLETED.value, TaskState.FAILED.value}:
            assert time.monotonic() < deadline
            time.sleep(0.01)
            task = client.objective_tasks(task.task_id)[0]
        assert task.state == TaskState.COMPLETED.value
        assert task.steps[0].output["content"] == "remote result"
    finally:
        client.close()
        core.stop()
        _close_services(services)


def test_create_text_file_requires_approval_and_never_overwrites(tmp_path: Path) -> None:
    root, services, task = _write_services(
        tmp_path,
        PlannedStep(
            capability_id="fs.create_text_file",
            input={"path": "created.md", "content": "new UTF-8 content\n"},
            expected_outcome="create a reviewed text file",
            idempotency="non_idempotent",
        ),
    )
    try:
        assert task.state is TaskState.AWAITING_APPROVAL
        assert "Create text file: created.md" in task.steps[0].review_preview
        assert "new UTF-8 content" in task.steps[0].review_preview
        with pytest.raises(TaskApprovalRequired):
            services.agent.run_task(task.task_id)
        services.agent.approve_plan(task.task_id, task.plan_hash)
        completed = services.agent.run_task(task.task_id)
        assert completed.state is TaskState.COMPLETED
        assert completed.steps[0].output["created"] is True
        assert (root / "created.md").read_text(encoding="utf-8") == "new UTF-8 content\n"
        with pytest.raises(Exception, match="already exists"):
            services.capability_registry.get("fs.create_text_file").handler(
                {"path": "created.md", "content": "overwrite"}
            )
        audit = [
            event
            for event in services.permission_gateway.audit_trail()
            if event.task_id == task.task_id and event.decision == "execution_event"
        ]
        assert [event.outcome for event in audit] == ["started", "succeeded"]
        assert all("new UTF-8 content" not in json.dumps(event.as_dict()) for event in audit)
        experience = services.experience_recorder.list_experiences()[0]
        assert "new UTF-8 content" not in json.dumps(experience.as_dict())
        with pytest.raises(TaskIsTerminal):
            services.agent.run_task(task.task_id)
    finally:
        _close_services(services)


def test_replacement_preview_is_digest_bound_and_keeps_recovery_backup(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "existing.txt"
    target.write_text("original line\n", encoding="utf-8")
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    try:
        with pytest.raises(ValueError, match="modification target does not exist"):
            task = services.agent.create_task_from_objective(
                services.task_manager.create_objective("replace the file"),
                steps=[
                    PlannedStep(
                        capability_id="fs.replace_text_file",
                        input={"path": "missing.txt", "content": "replacement line\n"},
                        idempotency="non_idempotent",
                    )
                ],
            )
        task = services.agent.create_task_from_objective(
            services.task_manager.create_objective("replace the file"),
            steps=[
                PlannedStep(
                    capability_id="fs.replace_text_file",
                    input={"path": "existing.txt", "content": "replacement line\n"},
                    expected_outcome="replace the reviewed file contents",
                    idempotency="non_idempotent",
                )
            ],
        )
        assert "-original line" in task.steps[0].review_preview
        assert "+replacement line" in task.steps[0].review_preview
        assert len(task.steps[0].input["expected_sha256"]) == 64
        services.agent.approve_plan(task.task_id, task.plan_hash)
        changed = services.agent.run_task(task.task_id)
        assert changed.state is TaskState.COMPLETED
        assert target.read_text(encoding="utf-8") == "replacement line\n"
        recovery = root / changed.steps[0].output["recovery_path"]
        assert changed.steps[0].output["recovery_status"] == "backup_created"
        assert recovery.read_text(encoding="utf-8") == "original line\n"
    finally:
        _close_services(services)


def test_replacement_rejects_target_changed_after_review(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "existing.txt"
    target.write_text("before review\n", encoding="utf-8")
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    try:
        task = services.agent.create_task_from_objective(
            services.task_manager.create_objective("replace file"),
            steps=[
                PlannedStep(
                    capability_id="fs.replace_text_file",
                    input={"path": "existing.txt", "content": "proposed\n"},
                    idempotency="non_idempotent",
                )
            ],
        )
        target.write_text("changed after review\n", encoding="utf-8")
        services.agent.approve_plan(task.task_id, task.plan_hash)
        result = services.agent.run_task(task.task_id)
        assert result.state is TaskState.FAILED
        assert "changed after review" in result.steps[0].error
        assert target.read_text(encoding="utf-8") == "changed after review\n"
        assert not list(root.glob(".orion-recovery-*.txt"))
    finally:
        _close_services(services)


def test_replacement_plan_edit_after_approval_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "existing.txt"
    target.write_text("original\n", encoding="utf-8")
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    try:
        task = services.agent.create_task_from_objective(
            services.task_manager.create_objective("replace file"),
            steps=[
                PlannedStep(
                    capability_id="fs.replace_text_file",
                    input={"path": "existing.txt", "content": "approved body\n"},
                    idempotency="non_idempotent",
                )
            ],
        )
        services.agent.approve_plan(task.task_id, task.plan_hash)
        services.task_manager.update_step(
            task.task_id,
            task.steps[0].step_id,
            input={**task.steps[0].input, "content": "tampered body\n"},
        )
        result = services.agent.run_task(task.task_id)
        assert result.state is TaskState.FAILED
        assert result.failure_code == "approved_plan_invalid"
        assert target.read_text(encoding="utf-8") == "original\n"
    finally:
        _close_services(services)


def test_gateway_approval_revocation_blocks_workspace_write(tmp_path: Path) -> None:
    root, services, task = _write_services(
        tmp_path,
        PlannedStep(
            capability_id="fs.create_text_file",
            input={"path": "blocked.txt", "content": "must not be written"},
            idempotency="non_idempotent",
        ),
    )
    try:
        approved = services.agent.approve_plan(task.task_id, task.plan_hash)
        for approval_id in approved.steps[0].permission_approval_ids:
            services.permission_gateway.revoke_approval(approval_id)
        result = services.agent.run_task(task.task_id)
        assert result.state is TaskState.FAILED
        assert not (root / "blocked.txt").exists()
    finally:
        _close_services(services)


def test_failed_replacement_keeps_original_and_cleans_temporary_file(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "existing.txt"
    target.write_text("original\n", encoding="utf-8")
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    try:
        task = services.agent.create_task_from_objective(
            services.task_manager.create_objective("replace file"),
            steps=[
                PlannedStep(
                    capability_id="fs.replace_text_file",
                    input={"path": "existing.txt", "content": "proposed\n"},
                    idempotency="non_idempotent",
                )
            ],
        )
        services.agent.approve_plan(task.task_id, task.plan_hash)
        monkeypatch.setattr(
            "orion.capabilities.filesystem._replace_with_backup",
            lambda *_args: (_ for _ in ()).throw(OSError("simulated replacement failure")),
        )
        result = services.agent.run_task(task.task_id)
        assert result.state is TaskState.FAILED
        assert target.read_text(encoding="utf-8") == "original\n"
        assert not list(root.glob(".orion-pending-*.txt"))
        assert not list(root.glob(".orion-recovery-*.txt"))
    finally:
        _close_services(services)


def test_directory_creation_and_write_path_validation(tmp_path: Path) -> None:
    root, services, task = _write_services(
        tmp_path,
        PlannedStep(
            capability_id="fs.create_directory",
            input={"path": "new-folder"},
            expected_outcome="create one directory",
            idempotency="non_idempotent",
        ),
    )
    try:
        assert "Create one directory" in task.steps[0].review_preview
        services.agent.approve_plan(task.task_id, task.plan_hash)
        result = services.agent.run_task(task.task_id)
        assert result.state is TaskState.COMPLETED
        assert (root / "new-folder").is_dir()
        access = services.capability_registry.get("fs.create_text_file").handler.__self__
        for bad_path in ("../escape.txt", str(tmp_path / "outside.txt"), ".env"):
            with pytest.raises(WorkspaceAccessError):
                access.create_text_file({"path": bad_path, "content": "blocked"})
        with pytest.raises(WorkspaceAccessError, match="supported"):
            access.create_text_file({"path": "image.png", "content": "blocked"})
        with pytest.raises(WorkspaceAccessError, match="byte write limit"):
            access.create_text_file({"path": "large.txt", "content": "😀" * 20000})
    finally:
        _close_services(services)


def test_concurrent_create_is_atomic_and_cancellation_prevents_publication(
    tmp_path: Path,
) -> None:
    root, access = _workspace(tmp_path)
    barrier = threading.Barrier(3)
    outcomes: list[str] = []

    def create() -> None:
        barrier.wait()
        try:
            access.create_text_file({"path": "one.txt", "content": "one winner"})
            outcomes.append("created")
        except WorkspaceAccessError:
            outcomes.append("exists")

    workers = [threading.Thread(target=create) for _ in range(2)]
    for worker in workers:
        worker.start()
    barrier.wait()
    for worker in workers:
        worker.join(timeout=3)
    assert sorted(outcomes) == ["created", "exists"]
    assert (root / "one.txt").read_text(encoding="utf-8") == "one winner"

    cancelled = threading.Event()
    cancelled.set()
    result = access.create_text_file(
        {"path": "cancelled.txt", "content": "must not appear"}, cancel_event=cancelled
    )
    assert result["cancelled"] is True
    assert not (root / "cancelled.txt").exists()


def test_concurrent_replacements_serialize_on_target_digest(tmp_path: Path) -> None:
    root, access = _workspace(tmp_path)
    target = root / "same.txt"
    target.write_text("original\n", encoding="utf-8")
    expected = hashlib.sha256(target.read_bytes()).hexdigest()
    barrier = threading.Barrier(3)
    outcomes: list[str] = []

    def replace(content: str) -> None:
        barrier.wait()
        try:
            result = access.replace_text_file(
                {"path": "same.txt", "content": content, "expected_sha256": expected}
            )
            outcomes.append("modified" if result["modified"] else "cancelled")
        except WorkspaceAccessError:
            outcomes.append("stale")

    workers = [
        threading.Thread(target=replace, args=("first\n",)),
        threading.Thread(target=replace, args=("second\n",)),
    ]
    for worker in workers:
        worker.start()
    barrier.wait()
    for worker in workers:
        worker.join(timeout=3)
    assert sorted(outcomes) == ["modified", "stale"]
    assert target.read_text(encoding="utf-8") in {"first\n", "second\n"}
    assert len(list(root.glob(".orion-recovery-*.txt"))) == 1


def test_remote_plan_contains_write_preview_and_returns_created_result(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    step = PlannedStep(
        capability_id="fs.create_text_file",
        input={"path": "remote.txt", "content": "remote approved content"},
        expected_outcome="create a text file",
        idempotency="non_idempotent",
    )
    services = build_default_services(
        db_path=tmp_path / "orion.db",
        planner=_FilesystemPlanner(step),
        provider_config=ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),))),
    )
    core = OrionCore(token="filesystem-write-token", port=0, services=services)
    core.start()
    client = CoreApiClient(f"http://127.0.0.1:{core.api.port}", token="filesystem-write-token")
    try:
        task = client.submit_objective("create remote file", request_id="remote-write")
        deadline = time.monotonic() + 5
        while task.state == TaskState.CREATED.value:
            assert time.monotonic() < deadline
            time.sleep(0.01)
            task = client.objective_tasks(task.task_id)[0]
        assert task.state == TaskState.AWAITING_APPROVAL.value
        assert "+ remote approved content" in task.steps[0].review_preview
        client.approve_task(task.task_id, task.plan_hash, request_id="remote-write-approve")
        deadline = time.monotonic() + 5
        while task.state not in {TaskState.COMPLETED.value, TaskState.FAILED.value}:
            assert time.monotonic() < deadline
            time.sleep(0.01)
            task = client.objective_tasks(task.task_id)[0]
        assert task.state == TaskState.COMPLETED.value
        assert task.steps[0].output["created"] is True
        assert (root / "remote.txt").read_text(encoding="utf-8") == "remote approved content"
    finally:
        client.close()
        core.stop()
        _close_services(services)
