"""Deterministic, resource-aware model selection for resident tasks.

The router is policy-only: it does not load models, start processes, or infer
availability. Callers supply fresh runtime facts and ask ModelManager to load
the selected profile. This keeps routing testable and avoids implicit GPU work.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from math import isfinite


@dataclass(frozen=True, slots=True)
class ModelCandidate:
    """A model profile plus measured or conservatively estimated capabilities."""

    profile_id: str
    supported_tasks: frozenset[str]
    max_context_tokens: int
    estimated_vram_mb: int = 0
    estimated_latency_ms: float = 0.0
    quality_score: float = 0.5
    device: str = "gpu"
    available: bool = True
    health_state: str = "ready"
    device_id: str = ""

    def __post_init__(self) -> None:
        if not self.profile_id.strip():
            raise ValueError("profile_id must not be empty")
        if self.max_context_tokens < 1 or self.estimated_vram_mb < 0:
            raise ValueError("context must be positive and VRAM cannot be negative")
        if not isfinite(self.estimated_latency_ms) or self.estimated_latency_ms < 0:
            raise ValueError("estimated_latency_ms must be finite and non-negative")
        if not isfinite(self.quality_score) or not 0.0 <= self.quality_score <= 1.0:
            raise ValueError("quality_score must be between 0 and 1")
        if self.device not in {"gpu", "cpu", "hybrid"}:
            raise ValueError("device must be gpu, cpu, or hybrid")


@dataclass(frozen=True, slots=True)
class RoutingRequest:
    """Requirements and live resource budget for one inference task."""

    task: str
    input_tokens: int
    output_tokens: int
    available_vram_mb: int | None = None
    available_vram_by_device: Mapping[str, int] | None = None
    reserved_vram_mb: int = 512
    latency_budget_ms: float | None = None
    minimum_quality: float = 0.0
    excluded_profiles: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.task.strip():
            raise ValueError("task must not be empty")
        if self.input_tokens < 0 or self.output_tokens < 0:
            raise ValueError("token counts cannot be negative")
        if self.available_vram_mb is not None and self.available_vram_mb < 0:
            raise ValueError("available_vram_mb cannot be negative")
        if self.available_vram_by_device is not None:
            for device_id, memory_mb in self.available_vram_by_device.items():
                if (
                    not str(device_id).strip()
                    or isinstance(memory_mb, bool)
                    or memory_mb < 0
                ):
                    raise ValueError(
                        "per-device VRAM budgets require non-empty IDs and non-negative MiB"
                    )
        if self.reserved_vram_mb < 0:
            raise ValueError("reserved_vram_mb cannot be negative")
        if self.latency_budget_ms is not None and (
            not isfinite(self.latency_budget_ms) or self.latency_budget_ms <= 0
        ):
            raise ValueError("latency_budget_ms must be finite and positive")
        if not isfinite(self.minimum_quality) or not 0.0 <= self.minimum_quality <= 1.0:
            raise ValueError("minimum_quality must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    """Selected profile and machine-readable rejection explanations."""

    candidate: ModelCandidate | None
    reason: str
    rejected: dict[str, tuple[str, ...]]

    @property
    def selected_profile_id(self) -> str | None:
        return self.candidate.profile_id if self.candidate is not None else None

    @property
    def is_routable(self) -> bool:
        return self.candidate is not None


class ModelRouter:
    """Choose the smallest capable healthy model under the current resource budget.

    GPU memory is a hard constraint with an explicit reserve. CPU profiles stay
    eligible when declared as CPU. The router never assumes VRAM pooling.
    """

    def route(
        self, request: RoutingRequest, candidates: Iterable[ModelCandidate]
    ) -> RoutingDecision:
        rejected: dict[str, tuple[str, ...]] = {}
        eligible: list[ModelCandidate] = []
        required_context = request.input_tokens + request.output_tokens

        for candidate in candidates:
            reasons: list[str] = []
            if candidate.profile_id in request.excluded_profiles:
                reasons.append("profile excluded for this request")
            if not candidate.available or candidate.health_state != "ready":
                reasons.append("profile is unavailable or unhealthy")
            if (
                request.task not in candidate.supported_tasks
                and "general" not in candidate.supported_tasks
            ):
                reasons.append(f"task '{request.task}' is unsupported")
            if candidate.max_context_tokens < required_context:
                reasons.append(
                    f"context limit {candidate.max_context_tokens} is below {required_context}"
                )
            if candidate.quality_score < request.minimum_quality:
                reasons.append("quality score is below the requested minimum")
            if candidate.device in {"gpu", "hybrid"}:
                budget = request.available_vram_mb
                if request.available_vram_by_device is not None:
                    if not candidate.device_id:
                        reasons.append("GPU profile has no device ID for per-device VRAM matching")
                        budget = None
                    elif candidate.device_id not in request.available_vram_by_device:
                        reasons.append("no live VRAM budget exists for the candidate GPU device")
                        budget = None
                    else:
                        budget = request.available_vram_by_device[candidate.device_id]
                if budget is not None and candidate.estimated_vram_mb <= 0:
                    reasons.append("no VRAM estimate is available for this GPU profile")
                elif (
                    budget is not None
                    and candidate.estimated_vram_mb
                    > max(0, budget - request.reserved_vram_mb)
                ):
                    reasons.append(
                        "estimated VRAM exceeds this GPU's available budget after reserve"
                    )
            if (
                request.latency_budget_ms is not None
                and candidate.estimated_latency_ms > request.latency_budget_ms
            ):
                reasons.append("estimated latency exceeds the request budget")
            if reasons:
                rejected[candidate.profile_id] = tuple(reasons)
            else:
                eligible.append(candidate)

        if not eligible:
            return RoutingDecision(
                candidate=None,
                reason="no healthy model satisfies task, context, quality and resource constraints",
                rejected=rejected,
            )

        # Prefer smallest capable model, then lower latency, then higher quality.
        selected = min(
            eligible,
            key=lambda item: (
                0 if item.device != "cpu" else 1,
                item.estimated_vram_mb,
                item.estimated_latency_ms,
                -item.quality_score,
                item.profile_id,
            ),
        )
        return RoutingDecision(
            candidate=selected,
            reason="selected the smallest healthy model satisfying all request constraints",
            rejected=rejected,
        )
