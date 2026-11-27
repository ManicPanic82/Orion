"""Gaming and visual interaction for Orion."""

from orion.gaming.adapters_real import (
    CapturedFrame,
    GamingActionError,
    GamingCaptureError,
    GamingRealError,
    GamingSessionError,
    GamingUnavailableError,
    RealWindowSession,
    WindowOSAdapter,
    WindowScopeError,
)
from orion.gaming.manager import GamingManager
from orion.gaming.models import (
    ActionType,
    CaptureState,
    GamingAction,
    GamingEpisode,
    VisualObservation,
)

__all__ = [
    "ActionType",
    "CaptureState",
    "GamingAction",
    "GamingEpisode",
    "GamingManager",
    "VisualObservation",
    "CapturedFrame",
    "GamingActionError",
    "GamingCaptureError",
    "GamingRealError",
    "GamingSessionError",
    "GamingUnavailableError",
    "RealWindowSession",
    "WindowOSAdapter",
    "WindowScopeError",
]
# Aliases
VisualInteractionManager = GamingManager
