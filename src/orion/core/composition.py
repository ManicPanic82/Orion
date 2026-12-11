"""Composition helpers for Orion Core services.

Kept separate from :mod:`orion.core.services` so the service wiring stays
readable and each helper can be tested or replaced independently.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from orion.config.providers import ProviderConfiguration
from orion.memory.manager import MemoryManager
from orion.models.manager import ModelManager
from orion.models.profile import ModelProfile

__all__ = [
    "build_conversation_manager",
    "memory_settings_path",
    "register_filesystem_capabilities",
    "register_mock_model_profile",
]


def register_filesystem_capabilities(registry: Any, provider_config: ProviderConfiguration) -> None:
    """Register WorkspaceCapabilities for provider-configured filesystem roots."""
    fs = getattr(provider_config, "filesystem", None)
    roots = list(getattr(fs, "allowed_roots", ()) or ())
    if not roots:
        return
    from orion.capabilities.filesystem import WorkspaceCapabilities

    WorkspaceCapabilities(allowed_roots=[str(root) for root in roots]).register(registry)


def memory_settings_path(db_path: Any) -> Path | None:
    """Persist memory settings beside the database, never for a virtual DB."""
    path = Path(db_path)
    if str(path) == ":memory:" or str(path.parent) in {"", "."}:
        return None
    return path.parent / "memory_settings.json"


def build_conversation_manager(
    db_path: Any,
    model_manager: ModelManager,
    *,
    memory_manager: MemoryManager | None = None,
    capability_executor: object | None = None,
    task_agent: object | None = None,
) -> Any:
    """Compose a ConversationManager over a SQLite store and the core model manager."""
    from orion.conversations.manager import ConversationManager
    from orion.conversations.store import ConversationStore

    return ConversationManager(
        store=ConversationStore(db_path),
        model_manager=model_manager,
        memory_manager=memory_manager,
        capability_executor=capability_executor,
        task_agent=task_agent,
    )


def register_mock_model_profile(model_manager: ModelManager) -> ModelProfile:
    """Register and load the mock model profile (Phase 3 placeholder)."""
    profile = ModelProfile(profile_id="mock-base", base_model="mock")
    registered = model_manager.register(profile)
    model_manager.load(registered)
    return registered
