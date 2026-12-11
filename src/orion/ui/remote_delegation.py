"""Remote delegation adapter for the Workstation client.

The Delegation page is written against a duck-typed manager/provider. In remote
mode this adapter forwards the recorded handoff state and lifecycle over the
authenticated loopback Core API. It never submits work implicitly: the page
remains read-only and only progress/cancel/verification are exposed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orion.delegation.models import DelegationTask

__all__ = [
    "RemoteDelegationManager",
    "RemoteDelegationProvider",
    "RemoteDelegationServices",
]


@dataclass(frozen=True, slots=True)
class RemoteDelegationProvider:
    kind: str = ""
    is_mock: bool = False
    is_available: bool | None = None
    unavailable_reason: str = ""
    last_error: str = ""
    health_ok: bool = False

    def health(self) -> bool:
        return self.health_ok


@dataclass(frozen=True, slots=True)
class RemoteDelegationServices:
    """Core-services-shaped wrapper consumed by ``DelegationViewModel``."""

    delegation_manager: RemoteDelegationManager


class RemoteDelegationManager:
    """Delegation-manager-shaped client over :class:`CoreApiClient`."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._state: dict[str, Any] = {}

    def _refresh(self) -> dict[str, Any]:
        try:
            self._state = dict(self._client.delegation_state())
        except Exception:  # noqa: BLE001 - the page reports unavailable separately
            self._state = {
                "available": False,
                "reason": "Delegation state could not be read from Orion Core.",
            }
        return self._state

    @property
    def provider(self) -> RemoteDelegationProvider | None:
        state = self._state or self._refresh()
        raw = state.get("provider")
        if not isinstance(raw, dict):
            return None
        return RemoteDelegationProvider(
            kind=str(raw.get("kind", "")),
            is_mock=bool(raw.get("is_mock", False)),
            is_available=raw.get("is_available"),
            unavailable_reason=str(raw.get("unavailable_reason", "") or ""),
            last_error=str(raw.get("last_error", "") or ""),
            health_ok=bool(state.get("health", False)),
        )

    def health(self) -> bool:
        return bool(self._refresh().get("health", False))

    def list_tasks(self) -> list[DelegationTask]:
        return [DelegationTask.from_dict(row) for row in self._client.delegation_tasks()]

    def get(self, task_id: str) -> DelegationTask:
        return DelegationTask.from_dict(self._client.delegation_task(task_id))

    def progress(self, task_id: str) -> DelegationTask:
        return self.get(task_id)

    def cancel(self, task_id: str) -> DelegationTask:
        return DelegationTask.from_dict(self._client.cancel_delegation_task(task_id))

    def verify_result(self, task_id: str) -> bool:
        return bool(self._client.verify_delegation_task(task_id).get("verified", False))

    def submit(
        self, payload: Any, *, parent_task_id: str | None = None, approval_id: str | None = None
    ) -> DelegationTask:
        row = self._client.submit_delegation(
            payload.as_dict(), parent_task_id=parent_task_id, approval_id=approval_id
        )
        return DelegationTask.from_dict(row)
