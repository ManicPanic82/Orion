"""Approvals page in remote mode: real Core API, no in-process gateway."""

from __future__ import annotations

from pathlib import Path

from orion.core.api import HOST
from orion.core.client import CoreApiClient
from orion.core.service import OrionCore
from orion.core.services import build_default_services
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.pages.approvals import ApprovalsPage

TOKEN = "remote-approvals-test-token"


def test_remote_approvals_page_reads_and_approves_through_the_api(qtbot, tmp_path: Path) -> None:
    core = OrionCore(
        token=TOKEN,
        host=HOST,
        port=0,
        services=build_default_services(db_path=tmp_path / "orion.db"),
    )
    core.start()
    client = CoreApiClient(f"http://{HOST}:{core.api.port}", token=TOKEN)
    provider = CoreStateProvider(client=client)
    try:
        approval = core.services.permission_gateway.request_approval(
            capability_id="fs.read_text_file", resource=str(tmp_path / "note.txt")
        )
        page = ApprovalsPage(provider)
        qtbot.addWidget(page)

        assert "supervised" in page._status_text.text().lower()
        assert page._approvals_list.count() == 1
        page._approvals_list.setCurrentRow(0)
        assert page._approve_button.isEnabled() is True

        page._approve_button.click()

        assert core.services.permission_gateway.get_approval(approval.approval_id).status.value == (
            "approved"
        )
    finally:
        provider.stop()
        core.stop()
