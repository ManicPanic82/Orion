"""Run one approved read-only capability against an isolated temporary workspace."""

from __future__ import annotations

import tempfile
from pathlib import Path

from orion.agent.models import PlannedStep
from orion.config.providers import FilesystemProviderConfig, ProviderConfiguration
from orion.core.services import build_default_services
from orion.tasks.models import TaskState


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="orion-filesystem-smoke-") as directory:
        root = Path(directory)
        workspace = root / "workspace"
        workspace.mkdir()
        fixture = workspace / "smoke.txt"
        fixture.write_text("Orion bounded filesystem smoke passed.\n", encoding="utf-8")
        services = build_default_services(
            db_path=root / "orion.db",
            provider_config=ProviderConfiguration(
                filesystem=FilesystemProviderConfig((str(workspace),))
            ),
        )
        try:
            objective = services.task_manager.create_objective("read the isolated smoke fixture")
            task = services.agent.create_task_from_objective(
                objective,
                steps=[
                    PlannedStep(
                        capability_id="fs.read_text",
                        input={"path": "smoke.txt"},
                        expected_outcome="return the isolated fixture text",
                        idempotency="read_only",
                    )
                ],
            )
            services.agent.approve_plan(task.task_id, task.plan_hash)
            finished = services.agent.run_task(task.task_id)
            if finished.state is not TaskState.COMPLETED:
                print(f"capability_state    : {finished.state.value}")
                print(f"failure_code        : {finished.failure_code}")
                step_error = finished.steps[0].error if finished.steps else "no step"
                print(f"step_error          : {step_error}")
                return 1
            content = finished.steps[0].output["content"]
            if "bounded filesystem smoke passed" not in content:
                print("result              : unexpected content")
                return 2
            audit = [
                item
                for item in services.permission_gateway.audit_trail()
                if item.task_id == task.task_id
            ]
            print("capability          : fs.read_text")
            print("workspace           : isolated temporary directory")
            print(f"task_state          : {finished.state.value}")
            print(f"bytes_read          : {finished.steps[0].output['bytes_read']}")
            print(f"audit_records       : {len(audit)}")
        finally:
            workflow_store = services.workflow_manager._store
            if workflow_store is not None:
                workflow_store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
