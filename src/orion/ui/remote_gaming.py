"""Remote gaming adapter for the Workstation client.

The Gaming page is written against a duck-typed manager and optional session.
In remote mode this adapter forwards the authoritative capture/session state and
recorded episode data over the authenticated loopback Core API. It never starts
capture or sends input: the page stays diagnostic and read-only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "RemoteGamingEpisode",
    "RemoteGamingManager",
    "RemoteGamingServices",
    "RemoteGamingSession",
]


@dataclass(frozen=True, slots=True)
class RemoteGamingSession:
    kind: str = ""
    is_mock: bool = False
    is_available: bool | None = None
    unavailable_reason: str = ""
    last_error: str = ""
    delivered_action_count: int | None = None
    actions_allowed: bool | None = None

    def is_action_allowed(self) -> bool | None:
        return self.actions_allowed


@dataclass(frozen=True, slots=True)
class RemoteGamingEpisode:
    """Episode summary: counts and metrics only, never observation image data."""

    episode_id: str
    task_id: str
    started_at: str
    ended_at: str | None
    reward: float
    success_metrics: dict[str, Any]
    observation_count: int
    action_count: int


@dataclass(frozen=True, slots=True)
class RemoteGamingServices:
    """Core-services-shaped wrapper consumed by ``GamingViewModel``."""

    gaming_manager: RemoteGamingManager
    gaming_session: RemoteGamingSession | None = None


class RemoteGamingManager:
    """Gaming-manager-shaped client over :class:`CoreApiClient`."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._state: dict[str, Any] = {}

    def _refresh(self) -> dict[str, Any]:
        try:
            self._state = dict(self._client.gaming_state())
        except Exception:  # noqa: BLE001 - the page reports unavailable separately
            self._state = {
                "available": False,
                "reason": "Gaming state could not be read from Orion Core.",
            }
        return self._state

    @property
    def selected_window(self) -> str:
        return str((self._state or self._refresh()).get("selected_window", "") or "")

    @property
    def foreground_window(self) -> str | None:
        value = (self._state or self._refresh()).get("foreground_window")
        return str(value) if value else None

    @property
    def capture_state(self) -> str:
        return str((self._state or self._refresh()).get("capture_state", "") or "")

    def is_action_allowed(self) -> bool | None:
        value = (self._state or self._refresh()).get("actions_allowed")
        return None if value is None else bool(value)

    @property
    def session(self) -> RemoteGamingSession | None:
        raw = (self._state or self._refresh()).get("session")
        if not isinstance(raw, dict):
            return None
        return RemoteGamingSession(
            kind=str(raw.get("kind", "")),
            is_mock=bool(raw.get("is_mock", False)),
            is_available=raw.get("is_available"),
            unavailable_reason=str(raw.get("unavailable_reason", "") or ""),
            last_error=str(raw.get("last_error", "") or ""),
            delivered_action_count=raw.get("delivered_action_count"),
            actions_allowed=(self._state or {}).get("actions_allowed"),
        )

    def list_episodes(self) -> list[RemoteGamingEpisode]:
        return [
            RemoteGamingEpisode(
                episode_id=str(row.get("episode_id", "")),
                task_id=str(row.get("task_id", "")),
                started_at=str(row.get("started_at", "")),
                ended_at=row.get("ended_at"),
                reward=float(row.get("reward", 0.0) or 0.0),
                success_metrics=dict(row.get("success_metrics") or {}),
                observation_count=int(row.get("observation_count", 0) or 0),
                action_count=int(row.get("action_count", 0) or 0),
            )
            for row in self._client.gaming_episodes()
        ]

    def get_episode(self, episode_id: str) -> RemoteGamingEpisode:
        row = self._client.gaming_episode(episode_id)
        return RemoteGamingEpisode(
            episode_id=str(row.get("episode_id", "")),
            task_id=str(row.get("task_id", "")),
            started_at=str(row.get("started_at", "")),
            ended_at=row.get("ended_at"),
            reward=float(row.get("reward", 0.0) or 0.0),
            success_metrics=dict(row.get("success_metrics") or {}),
            observation_count=int(row.get("observation_count", 0) or 0),
            action_count=int(row.get("action_count", 0) or 0),
        )
