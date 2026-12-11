"""Honest UI pages for Approvals, Automation and Workflows.

Every assertion here is about state displayed from an injected service or about
an explicitly unavailable state. No test accepts fabricated approval records.
"""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtWidgets import QLabel, QListWidget, QPushButton

from orion.mock.state_provider import MockStateProvider
from orion.navigation import DESTINATIONS, destination
from orion.permissions.gateway import PermissionGateway
from orion.permissions.models import ApprovalStatus, AutonomyMode, PermissionGrant
from orion.ui.pages.approvals import ApprovalsPage
from orion.ui.pages.automation import AutomationPage
from orion.ui.pages.workflows import WorkflowsPage
from orion.ui.viewmodels.approvals_vm import ApprovalsViewModel
from orion.ui.viewmodels.automation_vm import AutomationViewModel
from orion.ui.viewmodels.workflows_vm import WorkflowsViewModel
from orion.ui.widgets.status_pill import StatusPill
from orion.workflows.models import Goal, Procedure


def _services_provider(**services: object) -> SimpleNamespace:
    return SimpleNamespace(services=SimpleNamespace(**services))


def _items(page: QListWidget | object, object_name: str) -> list[str]:
    widget = page.findChild(QListWidget, object_name)  # type: ignore[attr-defined]
    assert widget is not None, f"missing list {object_name}"
    return [widget.item(i).text() for i in range(widget.count())]


def _pill_text(page: object) -> str:
    pill = page.findChild(StatusPill)  # type: ignore[attr-defined]
    assert pill is not None
    return pill.text()


# -- approvals -------------------------------------------------------------


def test_approvals_page_uses_real_gateway_and_approves(qtbot) -> None:
    gateway = PermissionGateway(mode=AutonomyMode.SUPERVISED)
    approval = gateway.request_approval(
        capability_id="automation.execute", action="run", resource="F:\\repo", risk="high"
    )
    gateway.decide("automation.execute", "F:\\repo", idempotency="non_idempotent")
    page = ApprovalsPage(_services_provider(permission_gateway=gateway))
    qtbot.addWidget(page)

    text = "\n".join(_items(page, "ApprovalsList"))
    assert "automation.execute" in text
    assert "status=pending" in text
    assert _pill_text(page) == "CONNECTED"
    # Recent gateway decisions are visible, not just counted.
    assert "decision=require_approval" in "\n".join(_items(page, "AuditList"))

    page.findChild(QListWidget, "ApprovalsList").setCurrentRow(0)
    page.findChild(QPushButton, "ApproveButton").click()

    assert gateway.get_approval(approval.approval_id).status is ApprovalStatus.APPROVED
    assert "status=approved" in "\n".join(_items(page, "ApprovalsList"))
    assert page.findChild(QLabel, "ActionMessage").text().startswith("Approved")


def test_approvals_page_denies_revokes_and_revokes_grants(qtbot) -> None:
    gateway = PermissionGateway()
    first = gateway.request_approval(capability_id="cap.a", action="a")
    second = gateway.request_approval(capability_id="cap.b", action="b")
    gateway.add_grant(PermissionGrant(capability_id="cap.g", resource="*"))
    page = ApprovalsPage(_services_provider(permission_gateway=gateway))
    qtbot.addWidget(page)

    approvals = page.findChild(QListWidget, "ApprovalsList")
    approvals.setCurrentRow(0)
    page.findChild(QPushButton, "DenyButton").click()
    assert gateway.get_approval(first.approval_id).status is ApprovalStatus.DENIED

    approvals.setCurrentRow(1)
    page.findChild(QPushButton, "RevokeApprovalButton").click()
    assert gateway.get_approval(second.approval_id).status is ApprovalStatus.REVOKED

    grants = page.findChild(QListWidget, "GrantsList")
    grants.setCurrentRow(0)
    page.findChild(QPushButton, "RevokeGrantButton").click()
    assert gateway.list_grants()[0].revoked is True
    assert "state=revoked" in "\n".join(_items(page, "GrantsList"))


def test_approvals_page_without_gateway_is_honestly_unavailable(qtbot) -> None:
    page = ApprovalsPage(MockStateProvider())
    qtbot.addWidget(page)

    assert _pill_text(page) == "UNAVAILABLE"
    assert "not connected" in page.findChild(QLabel).text() or any(
        "not connected" in label.text() for label in page.findChildren(QLabel)
    )
    assert _items(page, "ApprovalsList") == [
        "Permission Gateway is not connected. No approvals or grants are shown."
    ]
    assert _items(page, "AuditList") == [
        "Permission Gateway is not connected. No approvals or grants are shown."
    ]
    for name in (
        "ApproveButton",
        "DenyButton",
        "RevokeApprovalButton",
        "RevokeGrantButton",
    ):
        assert page.findChild(QPushButton, name).isEnabled() is False


def test_approvals_vm_reads_gateway_through_core_provider() -> None:
    # Duck-typed CoreServices stand-in: this test is about the lookup path,
    # not about composing every real subsystem.
    services = SimpleNamespace(permission_gateway=PermissionGateway())
    provider = SimpleNamespace(core=SimpleNamespace(services=services))
    vm = ApprovalsViewModel.from_provider(provider)

    assert vm.is_connected
    snapshot = vm.snapshot()
    assert snapshot.available
    assert snapshot.approvals == ()
    assert snapshot.error == ""

    assert ApprovalsViewModel(None).snapshot().available is False


# -- automation ------------------------------------------------------------


def test_automation_page_shows_real_allowlists_and_audit(qtbot) -> None:
    service = SimpleNamespace(
        approved_roots=("F:\\work",),
        allowed_executables=frozenset({"git.exe"}),
        execution_audit=lambda: [
            SimpleNamespace(
                timestamp="2026-11-26T00:00:00Z",
                request_id="req-1",
                executable="git.exe",
                exit_code=0,
                decision="allow",
            )
        ],
    )
    page = AutomationPage(_services_provider(automation=service))
    qtbot.addWidget(page)

    assert _pill_text(page) == "OPERATIONAL"
    assert "F:\\work" in _items(page, "ApprovedRootsList")
    assert "git.exe" in _items(page, "ExecutableAllowlist")
    assert "request_id=req-1" in "\n".join(_items(page, "ExecutionAuditList"))
    assert (
        page.findChildren(QPushButton) and page.findChild(QPushButton, "RefreshButton").isEnabled()
    )


def test_automation_page_without_service_is_unavailable(qtbot) -> None:
    page = AutomationPage(MockStateProvider())
    qtbot.addWidget(page)

    assert _pill_text(page) == "UNAVAILABLE"
    assert "unavailable" in "\n".join(label.text() for label in page.findChildren(QLabel)).lower()
    assert "not exposed" not in "\n".join(_items(page, "ExecutionAuditList"))
    assert "unavailable" in "\n".join(_items(page, "ApprovedRootsList")).lower()


def test_automation_page_reports_missing_audit_api(qtbot) -> None:
    service = SimpleNamespace(approved_roots=("F:\\work",), allowed_executables=("git.exe",))
    page = AutomationPage(_services_provider(automation_executor=service))
    qtbot.addWidget(page)

    assert _pill_text(page) == "OPERATIONAL"
    assert _items(page, "ExecutionAuditList") == [
        "Execution audit is not exposed by the connected automation service."
    ]


def test_automation_page_reads_facade_with_executor_allowlist(qtbot) -> None:
    # Matches the real AutomationService shape: roots on the facade, the
    # executable allowlist on its hardened executor, audit via audit_records().
    executor = SimpleNamespace(
        approved_roots=("F:\\work",), allowed_executables=frozenset({"git.exe"})
    )
    service = SimpleNamespace(
        approved_roots=("F:\\work",),
        executor=executor,
        audit_records=lambda: [
            SimpleNamespace(
                request_id="req-2", executable="git.exe", outcome="completed", exit_code=0
            )
        ],
    )
    page = AutomationPage(_services_provider(automation_service=service))
    qtbot.addWidget(page)

    assert "git.exe" in _items(page, "ExecutableAllowlist")
    audit = "\n".join(_items(page, "ExecutionAuditList"))
    assert "request_id=req-2" in audit
    assert "outcome=completed" in audit


def test_automation_vm_supports_service_aliases() -> None:
    service = SimpleNamespace(approved_roots=("F:\\work",))
    assert AutomationViewModel(SimpleNamespace(automation_executor=service)).is_connected
    assert AutomationViewModel(SimpleNamespace(command_executor=service)).is_connected
    assert AutomationViewModel(None).snapshot().available is False


def test_pages_accept_direct_service_and_gateway_injection(qtbot) -> None:
    services = SimpleNamespace(
        model_manager=object(),
        automation=SimpleNamespace(approved_roots=("F:\\work",), allowed_executables=()),
        workflow_manager=SimpleNamespace(list_procedures=lambda: [], list_goals=lambda: []),
    )
    automation_page = AutomationPage(services)
    workflows_page = WorkflowsPage(services)
    approvals_page = ApprovalsPage(PermissionGateway())
    for page in (automation_page, workflows_page, approvals_page):
        qtbot.addWidget(page)

    assert _pill_text(automation_page) == "OPERATIONAL"
    assert _pill_text(workflows_page) == "OPERATIONAL"
    assert _pill_text(approvals_page) == "CONNECTED"


# -- workflows -------------------------------------------------------------


def test_workflows_page_shows_review_permissions_and_budgets(qtbot) -> None:
    procedure = Procedure(
        procedure_id="proc-1",
        name="daily-brief",
        version="2",
        purpose="Collect morning evidence",
        steps=[{"id": "s1"}],
        permissions=["read:projects"],
        capability_ids=["project.inspect"],
    )
    goal = Goal(
        goal_id="goal-1",
        name="weekly-review",
        scope="F:\\work",
        permissions=["files.read"],
        budget_calls=3,
        budget_tokens=1000,
        budget_seconds=60.0,
        stop_conditions=["budget_exhausted"],
    )
    manager = SimpleNamespace(
        list_procedures=lambda: [procedure],
        list_goals=lambda: [goal],
    )
    page = WorkflowsPage(_services_provider(workflow_manager=manager))
    qtbot.addWidget(page)

    assert _pill_text(page) == "OPERATIONAL"
    procedures = "\n".join(_items(page, "ProceduresList"))
    assert "daily-brief" in procedures
    assert "review=pending" in procedures
    assert "read:projects" in procedures
    goals = "\n".join(_items(page, "GoalsList"))
    assert "weekly-review" in goals
    assert "tokens=1000" in goals
    assert "budget_exhausted" in goals


def test_workflows_page_without_manager_is_unavailable(qtbot) -> None:
    page = WorkflowsPage(MockStateProvider())
    qtbot.addWidget(page)

    assert _pill_text(page) == "UNAVAILABLE"
    assert "unavailable" in "\n".join(label.text() for label in page.findChildren(QLabel)).lower()
    assert _items(page, "GoalsList") == [
        "No Core services are connected. Workflow state is unavailable."
    ]


def test_workflows_vm_supports_service_aliases() -> None:
    manager = SimpleNamespace(list_procedures=lambda: [], list_goals=lambda: [])
    assert WorkflowsViewModel(SimpleNamespace(workflows=manager)).is_connected
    assert WorkflowsViewModel(None).snapshot().available is False


# -- navigation ------------------------------------------------------------


def test_new_destinations_exist_and_are_implemented() -> None:
    by_id = {item.id: item for item in DESTINATIONS}
    for page_id in ("approvals", "automation", "workflows"):
        assert by_id[page_id].implemented is True
        assert destination(page_id) is by_id[page_id]

    # Existing destinations must not be removed by this change.
    assert {
        "command_centre",
        "resident_ai",
        "agent_activity",
        "projects",
        "experience_learning",
        "model_manager",
        "system_monitor",
        "settings",
    } <= set(by_id)
