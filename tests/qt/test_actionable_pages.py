"""Actionable controls on the previously read-only Delegation and Workflows pages."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from orion.automation.wiring import AutomationConfig, AutomationService
from orion.delegation.manager import DelegationManager
from orion.delegation.models import DelegationPayload, DelegationStatus
from orion.delegation.provider import MockDelegationProvider
from orion.delegation.provider_real import RealDelegationProvider
from orion.permissions.gateway import PermissionGateway
from orion.permissions.models import ApprovalStatus, AutonomyMode
from orion.ui.pages.automation import AutomationPage
from orion.ui.pages.delegation import DelegationPage
from orion.ui.pages.workflows import WorkflowsPage
from orion.ui.viewmodels.automation_vm import AutomationViewModel
from orion.ui.viewmodels.delegation_vm import DelegationViewModel
from orion.ui.viewmodels.workflows_vm import WorkflowsViewModel
from orion.workflows.manager import WorkflowManager
from orion.workflows.models import Goal, Procedure, ReviewState


def test_delegation_page_cancels_and_verifies_the_selected_handoff(qtbot) -> None:
    manager = DelegationManager(provider=MockDelegationProvider())
    task = manager.submit(DelegationPayload(objective="summarise"))
    page = DelegationPage(
        view_model=DelegationViewModel(SimpleNamespace(delegation_manager=manager))
    )
    qtbot.addWidget(page)

    page._tasks_list.setCurrentRow(0)
    assert page.verify_task_button().isEnabled() is True
    page.verify_task_button().click()
    assert "Verification passed" in page.task_message_text()

    page._tasks_list.setCurrentRow(0)
    page.cancel_task_button().click()
    assert "Cancel handoff succeeded" in page.task_message_text()
    assert manager.get(task.task_id).status is DelegationStatus.CANCELLED


def test_workflows_page_reviews_a_procedure_and_controls_a_goal(qtbot) -> None:
    manager = WorkflowManager()
    procedure = manager.register_procedure(
        Procedure(name="Inspect repo", steps=[{"capability_id": "fs.list_directory"}])
    )
    goal = manager.create_goal(Goal(name="Daily review", scope="global"))
    page = WorkflowsPage(view_model=WorkflowsViewModel(SimpleNamespace(workflow_manager=manager)))
    qtbot.addWidget(page)

    page._procedures_list.setCurrentRow(0)
    assert page.approve_procedure_button().isEnabled() is True
    page.approve_procedure_button().click()
    assert "Approve procedure succeeded" in page.action_message_text()
    assert manager.get_procedure(procedure.procedure_id).review_state is ReviewState.APPROVED

    page._goals_list.setCurrentRow(0)
    page.pause_goal_button().click()
    assert manager.get_goal(goal.goal_id).enabled is False

    page._goals_list.setCurrentRow(0)
    page.resume_goal_button().click()
    assert manager.get_goal(goal.goal_id).enabled is True


def test_delegation_submission_requests_then_consumes_an_approval(qtbot, tmp_path) -> None:
    class FakeTransport:
        def __call__(self, request):
            return {
                "provider_task_id": "remote-1",
                "status": "completed",
                "result": {"summary": "done"},
                "artifacts": ["artifact.py"],
            }

    gateway = PermissionGateway(mode=AutonomyMode.SUPERVISED)
    provider = RealDelegationProvider(transport=FakeTransport(), gateway=gateway)
    manager = DelegationManager(provider=provider)
    page = DelegationPage(
        view_model=DelegationViewModel(SimpleNamespace(delegation_manager=manager))
    )
    qtbot.addWidget(page)
    page.handoff_objective_input().setText("summarise the repository")
    page.handoff_workspace_input().setText(str(tmp_path))

    page.submit_handoff_button().click()

    assert "Approval requested" in page.task_message_text()
    approval = gateway.list_approvals()[0]
    assert approval.status is ApprovalStatus.PENDING
    gateway.approve(approval.approval_id)

    page.handoff_approval_input().setText(approval.approval_id)
    page.submit_handoff_button().click()

    assert "Handoff submitted" in page.task_message_text()
    assert manager.list_tasks()[0].status is DelegationStatus.COMPLETED


def test_automation_page_approves_a_scoped_automation_request(qtbot, tmp_path) -> None:
    gateway = PermissionGateway(mode=AutonomyMode.SUPERVISED)
    service = AutomationService(
        AutomationConfig(
            approved_roots=[str(tmp_path)],
            allowed_executables={sys.executable},
            permission_gateway=gateway,
        )
    )
    approval = gateway.request_approval(
        capability_id="automation.execute", action="execute", resource="*"
    )
    # A different capability's approval must not appear on this page.
    gateway.request_approval(capability_id="fs.read_text_file", resource=str(tmp_path))

    page = AutomationPage(
        view_model=AutomationViewModel(SimpleNamespace(automation_service=service))
    )
    qtbot.addWidget(page)

    assert page._approvals_list.count() == 1
    page._approvals_list.setCurrentRow(0)
    assert page.approve_button().isEnabled() is True
    page.approve_button().click()

    assert "Approve succeeded" in page.approval_message_text()
    assert gateway.get_approval(approval.approval_id).status is ApprovalStatus.APPROVED
