"""Composition helpers for Orion Core services.

Kept separate from :mod:`orion.core.services` so the service wiring stays
readable and each helper can be tested or replaced independently.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from orion.config.providers import ProviderConfiguration
from orion.memory.manager import MemoryManager
from orion.models.manager import ModelManager
from orion.models.profile import ModelProfile
from orion.models.routing import ModelCandidate, RoutingRequest

__all__ = [
    "build_conversation_manager",
    "build_runtime_routing_provider",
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
    routing_provider: Any = None,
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
        routing_provider=routing_provider,
    )


def routing_benchmark_is_fresh(
    routing: dict[str, Any], *, now: datetime | None = None
) -> bool:
    """Require timestamped, bounded-age benchmark evidence before auto-routing."""
    try:
        benchmark_id = str(routing["benchmark_id"]).strip()
        measured_at = datetime.fromisoformat(
            str(routing["benchmark_measured_at"]).replace("Z", "+00:00")
        )
        max_age_days = float(routing["benchmark_max_age_days"])
        current = now or datetime.now(UTC)
        if measured_at.tzinfo is None or current.tzinfo is None:
            return False
        age = current.astimezone(UTC) - measured_at.astimezone(UTC)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return (
        bool(benchmark_id)
        and math.isfinite(max_age_days)
        and 0 < max_age_days <= 30
        and timedelta(0) <= age <= timedelta(days=max_age_days)
    )


def build_runtime_routing_provider(model_manager: ModelManager, hardware_manager: Any):
    """Build conservative routing inputs from benchmark evidence and live telemetry.

    GPU budgets use only per-device samples no older than 30 seconds. Profiles
    must carry fresh metadata.routing generated from a validated benchmark.
    Unknown capabilities and device data are not guessed.
    """
    def provide(input_tokens: int, output_tokens: int, task: str = "general"):
        now = datetime.now(UTC)
        profiles = model_manager.list_profiles()

        # Routing is only useful with fresh device budgets. Refresh the
        # read-only telemetry snapshot on demand when a GPU-routable profile
        # exists but the cache is empty/stale. Avoid spawning PowerShell for
        # ordinary turns when no profile has opted into GPU routing.
        has_gpu_profile = any(
            isinstance(getattr(profile, "metadata", None), dict)
            and isinstance(profile.metadata.get("routing"), dict)
            and str(profile.metadata["routing"].get("device", "")).lower()
            in {"gpu", "hybrid"}
            for profile in profiles
        )

        def fresh_gpu_snapshots():
            fresh = []
            for snapshot in hardware_manager.get_telemetry():
                gpu = getattr(snapshot, "gpu", None)
                if gpu is None or not getattr(gpu, "device_id", ""):
                    continue
                try:
                    timestamp = datetime.fromisoformat(
                        snapshot.timestamp.replace("Z", "+00:00")
                    )
                    if timestamp.tzinfo is None:
                        continue
                    age = (now - timestamp.astimezone(UTC)).total_seconds()
                except (AttributeError, TypeError, ValueError, OverflowError):
                    continue
                if 0 <= age <= 30:
                    fresh.append(snapshot)
            return fresh

        fresh_snapshots = fresh_gpu_snapshots()
        if has_gpu_profile and not fresh_snapshots:
            refresh = getattr(hardware_manager, "request_telemetry_refresh", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    # A failed read is not a reason to invent a budget. The
                    # candidate is rejected until a fresh sample is recorded.
                    pass
            # Do not wait for the background PowerShell query here. If the
            # current snapshot is stale, this turn safely retains the active
            # model and a later turn can use the refreshed sample.
            fresh_snapshots = fresh_gpu_snapshots()

        budgets: dict[str, int] = {}
        for snapshot in fresh_snapshots:
            gpu = snapshot.gpu
            total = float(getattr(snapshot, "vram_total_mb", 0) or 0)
            used = float(getattr(snapshot, "vram_used_mb", 0) or 0)
            if total > 0 and 0 <= used <= total:
                budgets[gpu.device_id] = max(0, int(total - used))

        try:
            health = model_manager.host.health_check()
            healthy = getattr(getattr(health, "status", None), "value", "") == "ok"
        except Exception:
            healthy = False

        candidates: list[ModelCandidate] = []
        for profile in profiles:
            metadata = getattr(profile, "metadata", {}) or {}
            routing = metadata.get("routing", {}) if isinstance(metadata, dict) else {}
            if not isinstance(routing, dict) or not routing_benchmark_is_fresh(routing, now=now):
                continue
            tasks = routing.get("supported_tasks")
            device = str(routing.get("device", "")).lower()
            if not isinstance(tasks, (list, tuple, set)) or not tasks:
                continue
            if device not in {"cpu", "gpu", "hybrid"}:
                continue
            try:
                estimated_vram = int(routing.get("estimated_vram_mb", 0))
                latency = float(routing["estimated_latency_ms"])
                quality = float(routing["quality_score"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            gpu_uuid = str(routing.get("gpu_uuid", "") or "")
            if device in {"gpu", "hybrid"} and (not gpu_uuid or estimated_vram <= 0):
                continue
            candidates.append(
                ModelCandidate(
                    profile_id=profile.profile_id_or_name,
                    supported_tasks=frozenset(str(task) for task in tasks if str(task)),
                    max_context_tokens=profile.context_limit,
                    estimated_vram_mb=estimated_vram,
                    estimated_latency_ms=latency,
                    quality_score=quality,
                    device=device,
                    available=healthy,
                    health_state="ready" if healthy else "unhealthy",
                    device_id=gpu_uuid,
                )
            )
        if not candidates:
            return None
        return (
            RoutingRequest(
                task=task,
                input_tokens=max(0, input_tokens),
                output_tokens=max(0, output_tokens),
                available_vram_by_device=budgets,
                reserved_vram_mb=512,
            ),
            candidates,
        )
    return provide


def register_mock_model_profile(model_manager: ModelManager) -> ModelProfile:
    """Register and load the mock model profile (Phase 3 placeholder)."""
    profile = ModelProfile(profile_id="mock-base", base_model="mock")
    registered = model_manager.register(profile)
    model_manager.load(registered)
    return registered
