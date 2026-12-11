"""Gaming and visual interaction models for Orion."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class CaptureState(StrEnum):
    OFF = "off"
    ACTIVE = "active"
    STOPPED = "stopped"


class ActionType(StrEnum):
    KEY = "key"
    MOUSE = "mouse"
    RESIZE = "resize"
    NAVIGATE = "navigate"


@dataclass(slots=True)
class VisualObservation:
    frame_id: str = field(default_factory=lambda: str(uuid4()))
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    window_handle: str = ""
    image_data: str = ""  # base64
    width: int = 0
    height: int = 0
    task_id: str = ""


@dataclass(slots=True)
class GamingAction:
    action_id: str = field(default_factory=lambda: str(uuid4()))
    action_type: ActionType = ActionType.KEY
    keys: list[str] = field(default_factory=list)
    button: str = ""
    coords: tuple[int, int] | None = None
    duration_ms: int = 50
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    task_id: str = ""
    episode_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type.value,
            "keys": list(self.keys),
            "button": self.button,
            "coords": self.coords,
            "duration_ms": self.duration_ms,
            "timestamp": self.timestamp,
            "task_id": self.task_id,
            "episode_id": self.episode_id,
        }


@dataclass(slots=True)
class GamingEpisode:
    episode_id: str = field(default_factory=lambda: str(uuid4()))
    task_id: str = ""
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    ended_at: str | None = None
    observations: list[VisualObservation] = field(default_factory=list)
    actions: list[GamingAction] = field(default_factory=list)
    success_metrics: dict[str, Any] = field(default_factory=dict)
    reward: float = 0.0
    notes: str = ""

    def as_experience(self):
        """Convert this episode into a structured, non-training experience record.

        The outcome is ``inconclusive`` unless the recorded metrics state an
        explicit boolean ``success``; a reward alone is never treated as proof
        of success. The resulting experience is pending review and is not
        eligible for training.
        """
        from orion.experience.models import Experience, ExperienceAction, OutcomeClass

        explicit = self.success_metrics.get("success")
        if explicit is True:
            outcome = OutcomeClass.SUCCESS
        elif explicit is False:
            outcome = OutcomeClass.FAILURE
        else:
            outcome = OutcomeClass.INCONCLUSIVE
        actions = [
            ExperienceAction(
                capability_id=f"gaming.{action.action_type.value}",
                input={
                    "keys": list(action.keys),
                    "button": action.button,
                    "coords": list(action.coords) if action.coords else None,
                    "duration_ms": action.duration_ms,
                },
                observed_result=None,
                verified_outcome="",
                permission_decision="",
            )
            for action in self.actions
        ]
        return Experience(
            task_id=self.task_id,
            outcome=outcome,
            actions=actions,
            scope="gaming",
            metadata={
                "source": "gaming",
                "episode_id": self.episode_id,
                "started_at": self.started_at,
                "ended_at": self.ended_at,
                "reward": self.reward,
                "success_metrics": dict(self.success_metrics),
                "observation_count": len(self.observations),
                "action_count": len(self.actions),
                "notes": self.notes,
            },
        )
