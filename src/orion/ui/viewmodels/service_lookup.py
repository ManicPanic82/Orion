"""Duck-typed lookup of Core services for Workstation view models.

The UI is a client of the provider. It must not assume a concrete provider or
service class exists: a mock provider has no Core, and a partially wired Core
may not expose an optional subsystem yet. Missing services are reported as
unavailable rather than replaced with simulated state.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "AUTOMATION_SERVICE_NAMES",
    "DELEGATION_SERVICE_NAMES",
    "GAMING_SERVICE_NAMES",
    "VOICE_SERVICE_NAMES",
    "WORKFLOW_SERVICE_NAMES",
    "gateway_from_provider",
    "service_from_services",
    "services_from_provider",
]

# Presence of any of these attributes identifies a CoreServices-like object
# injected directly instead of through a provider.
_CORE_SERVICE_MARKERS = (
    "permission_gateway",
    "task_manager",
    "model_manager",
    "experience_recorder",
    "capability_registry",
    "agent",
    "learning_manager",
    "memory_manager",
    "hardware_manager",
    "project_manager",
)

# Ordered aliases for the optional automation / workflow services. The first
# configured attribute wins; adding a new alias here does not change any page.
AUTOMATION_SERVICE_NAMES: tuple[str, ...] = (
    "automation",
    "automation_executor",
    "automation_service",
    "command_executor",
)
WORKFLOW_SERVICE_NAMES: tuple[str, ...] = (
    "workflow_manager",
    "workflows",
    "workflow_service",
)
VOICE_SERVICE_NAMES: tuple[str, ...] = ("voice_manager", "voice")
DELEGATION_SERVICE_NAMES: tuple[str, ...] = ("delegation_manager", "delegation")
GAMING_SERVICE_NAMES: tuple[str, ...] = ("gaming_manager", "gaming", "gaming_session")


def _safe_attr(obj: Any, name: str) -> Any | None:
    """A guarded getattr: remote providers deliberately refuse service access."""
    if obj is None:
        return None
    try:
        return getattr(obj, name, None)
    except (AttributeError, RuntimeError):
        return None


def services_from_provider(provider: Any) -> Any | None:
    """Return ``provider.services`` or ``provider.core.services`` when present."""
    services = _safe_attr(provider, "services")
    if services is None:
        services = _safe_attr(_safe_attr(provider, "core"), "services")
    if services is None and any(hasattr(provider, name) for name in _CORE_SERVICE_MARKERS):
        return provider
    return services


def service_from_services(services: Any, names: tuple[str, ...]) -> Any | None:
    """Return the first non-``None`` attribute of ``services`` named in ``names``."""
    if services is None:
        return None
    for name in names:
        candidate = getattr(services, name, None)
        if candidate is not None:
            return candidate
    return None


def gateway_from_provider(provider: Any) -> Any | None:
    """Return the permission gateway from a provider, or ``None`` if absent.

    A gateway may also be injected directly (useful for tests and for a page
    constructed with a single service instead of a whole provider).
    """
    if callable(getattr(provider, "list_approvals", None)):
        return provider
    return getattr(services_from_provider(provider), "permission_gateway", None)
