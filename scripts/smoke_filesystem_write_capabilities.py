"""Run approved workspace writes in an isolated temporary directory."""

from __future__ import annotations

import tempfile
from pathlib import Path

from orion.agent.models import PlannedStep
from orion.config.providers import FilesystemProviderConfig, ProviderConfiguration
from orion.core.services import build_default_services
from orion.tasks.models import TaskState


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="orion-filesystem-write-smoke-") as directory:
        base = Path(directory)
        workspace = base / "workspace"
        workspace.mkdir()
        services = build_default_services(
            db_path=base / "orion.db",
            provider_config=ProviderConfiguration(
                filesystem=FilesystemProviderConfig((str(workspace),))
            ),
        )
        try:
            created = _run_approved(
                services,
                "create the smoke file",
                PlannedStep(
                    capability_id="fs.create_text_file",
                    input={"path": "smoke.txt", "content": "original smoke text\n"},
                    expected_outcome="create the isolated text file",
                    idempotency="non_idempotent",
                ),
            )
            if created.state is not TaskState.COMPLETED:
                return _failed("create", created)

            replaced = _run_approved(
                services,
                "replace the smoke file",
                PlannedStep(
                    capability_id="fs.replace_text_file",
                    input={"path": "smoke.txt", "content": "replacement smoke text\n"},
                    expected_outcome="replace the reviewed isolated text file",
                    idempotency="non_idempotent",
                ),
            )
            if replaced.state is not TaskState.COMPLETED:
                return _failed("replace", replaced)

            directory_task = _run_approved(
                services,
                "create the smoke subdirectory",
                PlannedStep(
                    capability_id="fs.create_directory",
                    input={"path": "smoke-folder"},
                    expected_outcome="create one isolated directory",
                    idempotency="non_idempotent",
                ),
            )
            if directory_task.state is not TaskState.COMPLETED:
                return _failed("directory", directory_task)

            recovery_path = workspace / replaced.steps[0].output["recovery_path"]
            if (workspace / "smoke.txt").read_text(encoding="utf-8") != "replacement smoke text\n":
                print("result              : replacement content mismatch")
                return 2
            if recovery_path.read_text(encoding="utf-8") != "original smoke text\n":
                print("result              : recovery content mismatch")
                return 3
            if not (workspace / "smoke-folder").is_dir():
                print("result              : directory was not created")
                return 4

            audit = [
                record
                for record in services.permission_gateway.audit_trail()
                if record.decision == "execution_event"
            ]
            print("capabilities        : create, replace, create directory")
            print("workspace           : isolated temporary directory")
            print("approval            : reviewed plan and gateway authorization per operation")
            print("task_states         : all three operations completed")
            print("recovery            : original content verified in backup")
            print(f"execution_audits    : {len(audit)}")
        finally:
            store = services.workflow_manager._store
            if store is not None:
                store.close()
    return 0


def _run_approved(services, objective_text: str, step: PlannedStep):
    objective = services.task_manager.create_objective(objective_text)
    task = services.agent.create_task_from_objective(objective, steps=[step])
    if task.state is not TaskState.AWAITING_APPROVAL or not task.plan_hash:
        raise RuntimeError("write proposal did not stop for plan review")
    if not task.steps[0].review_preview:
        raise RuntimeError("write proposal did not provide a review preview")
    services.agent.approve_plan(task.task_id, task.plan_hash)
    return services.agent.run_task(task.task_id)


def _failed(label: str, task) -> int:
    step_error = task.steps[0].error if task.steps else "no step"
    print(f"{label}_state         : {task.state.value}")
    print(f"{label}_error         : {step_error}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
