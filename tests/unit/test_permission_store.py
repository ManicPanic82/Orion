"""Durable permission state: grants, approvals and audit survive restarts."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from orion.permissions.gateway import PermissionGateway
from orion.permissions.models import (
    ApprovalStatus,
    AutonomyMode,
    PermissionDecision,
    PermissionGrant,
)
from orion.permissions.store import PermissionStore


def _gateway(db: Path, mode: AutonomyMode = AutonomyMode.SUPERVISED) -> PermissionGateway:
    return PermissionGateway(mode=mode, store=PermissionStore(db))


def test_grants_survive_restart(tmp_path: Path) -> None:
    db = tmp_path / "orion.db"
    first = _gateway(db, AutonomyMode.INDEPENDENT)
    grant = first.add_grant(
        PermissionGrant(
            capability_id="write_file",
            action="write_file",
            resource="/workspace/*",
            scope="files.write",
        )
    )

    second = _gateway(db, AutonomyMode.INDEPENDENT)
    restored = {g.grant_id: g for g in second.list_grants()}
    assert grant.grant_id in restored
    assert restored[grant.grant_id].resource == grant.resource
    decision = second.decide(
        "write_file",
        "/workspace/a.txt",
        scope="files.write",
        idempotency="non_idempotent",
    )
    assert decision.decision is PermissionDecision.ALLOW


def test_revocation_survive_restart(tmp_path: Path) -> None:
    db = tmp_path / "orion.db"
    first = _gateway(db, AutonomyMode.INDEPENDENT)
    grant = first.add_grant(
        PermissionGrant(capability_id="write_file", action="write_file", resource="/workspace/*")
    )
    assert first.revoke_grant(grant.grant_id) is True

    second = _gateway(db, AutonomyMode.INDEPENDENT)
    assert all(g.revoked for g in second.list_grants())
    decision = second.decide("write_file", "/workspace/a.txt", idempotency="non_idempotent")
    assert decision.decision is PermissionDecision.DENY


def test_approval_consumption_and_audit_survive_restart(tmp_path: Path) -> None:
    db = tmp_path / "orion.db"
    first = _gateway(db)
    request = first.request_approval(
        capability_id="write_file", resource="/workspace/a.txt", scope="files.write"
    )
    first.approve(request.approval_id)
    context = dict(
        capability_id="write_file",
        resource="/workspace/a.txt",
        scope="files.write",
        idempotency="non_idempotent",
    )
    allowed = first.decide(approval_id=request.approval_id, **context)
    assert allowed.decision is PermissionDecision.ALLOW
    audit_count = len(first.audit_trail())
    assert audit_count >= 2

    second = _gateway(db)
    approval = second.get_approval(request.approval_id)
    assert approval.status is ApprovalStatus.CONSUMED
    assert len(second.audit_trail()) == audit_count
    replay = second.decide(approval_id=request.approval_id, **context)
    assert replay.decision is PermissionDecision.DENY
    assert replay.rationale_code == "approval_invalid"


def test_explicit_approval_survives_restart(tmp_path: Path) -> None:
    db = tmp_path / "orion.db"
    first = _gateway(db)
    request = first.request_approval(
        capability_id="write_file", resource="/workspace/a.txt", scope="files.write"
    )
    first.approve(request.approval_id)
    context = dict(
        capability_id="write_file",
        resource="/workspace/a.txt",
        scope="files.write",
        idempotency="non_idempotent",
    )

    second = _gateway(db)
    assert second.get_approval(request.approval_id).status is ApprovalStatus.APPROVED
    assert second.decide(approval_id=request.approval_id, **context).decision is (
        PermissionDecision.ALLOW
    )


def test_caller_mode_cannot_weaken_restricted(tmp_path: Path) -> None:
    gateway = _gateway(tmp_path / "orion.db", AutonomyMode.RESTRICTED)
    decision = gateway.decide(
        "write_file",
        "/workspace/a.txt",
        idempotency="non_idempotent",
        mode=AutonomyMode.SUPERVISED,
    )
    assert decision.decision is PermissionDecision.DENY
    assert decision.rationale_code == "restricted_mode"


def test_corrupt_grant_state_fails_closed(tmp_path: Path) -> None:
    db = tmp_path / "orion.db"
    store = PermissionStore(db)
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "INSERT INTO permission_grants (grant_id, payload) VALUES (?, ?)",
            ("broken", "{not json"),
        )
        conn.commit()
    finally:
        conn.close()

    gateway = PermissionGateway(mode=AutonomyMode.INDEPENDENT, store=store)
    assert gateway.list_grants() == []
    decision = gateway.decide("write_file", "/workspace/a.txt", idempotency="non_idempotent")
    assert decision.decision is PermissionDecision.DENY
