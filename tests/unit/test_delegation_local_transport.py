"""Scenario G: delegation workflow through the concrete local transport.

Exercises the real ``RealDelegationProvider`` with ``LocalDelegationTransport``
and the real PermissionGateway. The transport is in-process only; no external
service or network is used.
"""

from __future__ import annotations

import threading
import time

import pytest

from orion.delegation.local_transport import LocalDelegationTransport
from orion.delegation.models import DelegationPayload
from orion.delegation.provider_real import (
    DelegationPermissionError,
    DelegationTransportError,
    RealDelegationProvider,
)
from orion.permissions.gateway import PermissionGateway
from orion.permissions.models import PermissionGrant
from orion.permissions.store import PermissionStore


def _payload() -> DelegationPayload:
    return DelegationPayload(
        objective="Produce a local summary artifact",
        scope="local-summary",
        constraints={},
        allowed_workspace="C:\\Orion\\data",
        expected_artifacts=["summary.txt"],
        acceptance_criteria=["summary is present"],
    )


def _gateway(tmp_path):
    gateway = PermissionGateway(mode="supervised", store=PermissionStore(tmp_path / "perm.db"))
    for action in ("submit", "cancel"):
        gateway.add_grant(
            PermissionGrant(
                capability_id="delegation.external_transfer",
                action=action,
                resource="*",
                scope="*",
                persistent=False,
            )
        )
    return gateway


def _handler(request):
    objective = request["payload"]["objective"]
    return {
        "status": "completed",
        "result": {"objective": objective, "summary": "done locally"},
        "artifacts": ["summary.txt"],
    }


def _provider(transport, tmp_path, *, verifier=None):
    return RealDelegationProvider(
        transport=transport,
        gateway=_gateway(tmp_path),
        verifier=verifier,
    )


def _verifier(task, result):
    return bool(result.get("summary")) and task.artifacts == ["summary.txt"]


def _settle(provider, task_id, *, timeout_s: float = 3.0):
    """Poll progress until a terminal status, as an async caller must."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        current = provider.progress(task_id)
        if current.status.value not in {"submitted", "running"}:
            return current
        time.sleep(0.01)
    raise AssertionError("delegation task did not reach a terminal status")


def test_full_delegation_lifecycle_with_verification(tmp_path) -> None:
    transport = LocalDelegationTransport(_handler)
    provider = _provider(transport, tmp_path, verifier=_verifier)
    assert provider.is_mock is False
    assert provider.is_available is True

    task = provider.submit(_payload())
    assert task.provider_task_id

    # The concrete transport ran a real local handler. progress() is the
    # authoritative status source and carries the genuine result/artifacts.
    progressed = _settle(provider, task.task_id)
    assert progressed.result["summary"] == "done locally"
    assert progressed.artifacts == ["summary.txt"]
    assert progressed.status.value == "completed"
    task = progressed
    assert provider.verify(task.task_id) is True
    assert provider.is_verified(task.task_id) is True

    record = transport.record(task.provider_task_id)
    assert record.status == "completed"
    assert any(e["op"] == "submit" for e in transport.audit_trail())
    assert any(e["op"] == "handler_finished" for e in transport.audit_trail())


def test_malformed_handler_response_is_a_failure(tmp_path) -> None:
    transport = LocalDelegationTransport(lambda request: {"status": "completed", "artifacts": 123})
    provider = _provider(transport, tmp_path)
    task = _settle(provider, provider.submit(_payload()).task_id)
    assert task.status.value == "failed"
    assert provider.verify(task.task_id) is False


def test_handler_exception_becomes_failed_task(tmp_path) -> None:
    def failing(_request):
        raise RuntimeError("local handler exploded")

    provider = _provider(LocalDelegationTransport(failing), tmp_path)
    task = _settle(provider, provider.submit(_payload()).task_id)
    assert task.status.value == "failed"
    assert "local handler failed" in (task.error or "")


def test_handoff_without_inherited_permission_is_refused(tmp_path) -> None:
    transport = LocalDelegationTransport(_handler)
    # Bypass the provider's handoff builder and call the transport directly
    # with a handoff that does not carry Orion's inherited permission context.
    with pytest.raises(DelegationTransportError, match="inherit"):
        transport(
            {
                "handoff_id": "h1",
                "contract_version": "1.0",
                "payload": {"objective": "x"},
                "permission_context": {"inherited": False},
            }
        )


def test_duplicate_handoff_submit_is_idempotent(tmp_path) -> None:
    transport = LocalDelegationTransport(_handler)
    handoff = {
        "handoff_id": "same-handoff",
        "contract_version": "1.0",
        "payload": {"objective": "x"},
        "permission_context": {"inherited": True},
    }
    first = transport(handoff)
    second = transport(handoff)
    assert first["provider_task_id"] == second["provider_task_id"]
    assert any(e["op"] == "duplicate_submit" for e in transport.audit_trail())


def test_cancel_stops_running_task(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()

    def cooperative(_request, *, cancel_event=None):
        started.set()
        if cancel_event is not None:
            cancel_event.wait(5)
        release.set()
        return {"status": "completed", "result": {"done": True}, "artifacts": []}

    transport = LocalDelegationTransport(cooperative)
    provider = _provider(transport, tmp_path)
    task = provider.submit(_payload())
    assert started.wait(2)  # handler is genuinely running
    provider.cancel(task.task_id)
    assert release.wait(2)  # handler observed cancellation and exited

    record = transport.record(task.provider_task_id)
    assert record.status == "cancelled"
    assert any(e["op"] == "cancel" for e in transport.audit_trail())


def test_unauthorized_action_is_blocked_by_gateway(tmp_path) -> None:
    transport = LocalDelegationTransport(_handler)
    gateway = PermissionGateway(mode="supervised", store=PermissionStore(tmp_path / "perm.db"))
    # No grant: the provider must refuse before the transport is called.
    provider = RealDelegationProvider(transport=transport, gateway=gateway, verifier=_verifier)
    with pytest.raises(DelegationPermissionError):
        provider.submit(_payload())
    assert transport.audit_trail() == []
