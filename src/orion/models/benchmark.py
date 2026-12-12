"""Validated, reproducible model benchmark records.

Benchmark measurements are evidence, not guesses. Routing metadata is emitted
only from a fresh, identity-matched record with real device measurements.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_MAX_AGE = timedelta(days=30)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _positive_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return number


def _utc_datetime(value: str | datetime) -> datetime:
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        parsed = value
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("measured_at must include a timezone")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ModelBenchmark:
    """One completed benchmark run for one exact model/device configuration."""

    benchmark_id: str
    measured_at: str
    model_id: str
    model_revision: str
    model_sha256: str
    backend: str
    backend_version: str
    quantisation: str
    context_tokens: int
    device: str
    gpu_uuid: str | None
    gpu_name: str | None
    gpu_total_vram_mb: int | None
    driver_version: str | None
    cuda_version: str | None
    load_time_ms: float
    first_token_latency_ms: float
    prompt_tokens_per_second: float
    generation_tokens_per_second: float
    peak_vram_mb: int | None
    peak_ram_mb: int
    quality_score: float
    quality_dataset: str
    sample_count: int
    supported_tasks: tuple[str, ...] = field(default_factory=lambda: ("general",))
    adapter_id: str | None = None
    adapter_revision: str | None = None
    environment: Mapping[str, str] = field(default_factory=dict)
    failure_notes: str = ""
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported benchmark schema_version: {self.schema_version}")
        for name in (
            "benchmark_id", "model_id", "model_revision", "backend",
            "backend_version", "quantisation", "quality_dataset",
        ):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"{name} must not be empty")
        _utc_datetime(self.measured_at)
        if not _SHA256_RE.fullmatch(self.model_sha256.lower()):
            raise ValueError("model_sha256 must be a 64-character hexadecimal SHA-256")
        if self.device not in {"gpu", "cpu", "hybrid"}:
            raise ValueError("device must be gpu, cpu, or hybrid")
        if isinstance(self.context_tokens, bool) or self.context_tokens <= 0:
            raise ValueError("context_tokens must be positive")
        if isinstance(self.sample_count, bool) or self.sample_count <= 0:
            raise ValueError("sample_count must be positive")
        if isinstance(self.peak_ram_mb, bool) or self.peak_ram_mb <= 0:
            raise ValueError("peak_ram_mb must be positive")
        for name in (
            "load_time_ms", "first_token_latency_ms",
            "prompt_tokens_per_second", "generation_tokens_per_second",
        ):
            _positive_number(getattr(self, name), name)
        if isinstance(self.quality_score, bool) or not math.isfinite(self.quality_score):
            raise ValueError("quality_score must be finite")
        if not 0.0 <= self.quality_score <= 1.0:
            raise ValueError("quality_score must be between 0 and 1")
        if not self.supported_tasks or any(not str(task).strip() for task in self.supported_tasks):
            raise ValueError("supported_tasks must contain non-empty task labels")
        if self.device in {"gpu", "hybrid"}:
            if not self.gpu_uuid or not self.gpu_uuid.strip():
                raise ValueError("GPU benchmark requires gpu_uuid")
            if self.peak_vram_mb is None or self.peak_vram_mb <= 0:
                raise ValueError("GPU benchmark requires a positive peak_vram_mb")
            if self.gpu_total_vram_mb is None or self.gpu_total_vram_mb < self.peak_vram_mb:
                raise ValueError("gpu_total_vram_mb must cover peak_vram_mb")
            if not self.gpu_name or not self.driver_version:
                raise ValueError("GPU benchmark requires gpu_name and driver_version")
        elif any(value is not None for value in (self.gpu_uuid, self.peak_vram_mb)):
            raise ValueError("CPU-only benchmark must not claim GPU identity or VRAM")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ModelBenchmark:
        data = dict(value)
        data["supported_tasks"] = tuple(data.get("supported_tasks") or ("general",))
        return cls(**data)

    @classmethod
    def load(cls, path: str | Path) -> ModelBenchmark:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("benchmark artifact must contain a JSON object")
        return cls.from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["supported_tasks"] = list(self.supported_tasks)
        data["measured_at"] = _utc_datetime(self.measured_at).isoformat()
        return data

    def save(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(self.to_dict(), indent=2) + "\\n", encoding="utf-8")

    def is_fresh(
        self, *, now: datetime | None = None, max_age: timedelta = DEFAULT_MAX_AGE
    ) -> bool:
        current = _utc_datetime(now or datetime.now(UTC))
        measured = _utc_datetime(self.measured_at)
        age = current - measured
        return timedelta(0) <= age <= max_age

    def routing_metadata(
        self, *, now: datetime | None = None, max_age: timedelta = DEFAULT_MAX_AGE
    ) -> dict[str, Any]:
        """Return router-compatible facts only while this evidence is fresh."""
        if max_age <= timedelta(0) or max_age > DEFAULT_MAX_AGE:
            raise ValueError("max_age must be positive and no greater than 30 days")
        if not self.is_fresh(now=now, max_age=max_age):
            raise ValueError("benchmark is stale or measured_at is in the future")
        result: dict[str, Any] = {
            "supported_tasks": list(self.supported_tasks),
            "device": self.device,
            "estimated_latency_ms": float(self.first_token_latency_ms),
            "quality_score": float(self.quality_score),
            "benchmark_id": self.benchmark_id,
            "benchmark_measured_at": _utc_datetime(self.measured_at).isoformat(),
            "benchmark_max_age_days": max_age.total_seconds() / 86400,
            "generation_tokens_per_second": float(self.generation_tokens_per_second),
            "prompt_tokens_per_second": float(self.prompt_tokens_per_second),
            "measured_peak_vram_mb": self.peak_vram_mb,
        }
        if self.device in {"gpu", "hybrid"}:
            result["gpu_uuid"] = self.gpu_uuid
            result["estimated_vram_mb"] = math.ceil(self.peak_vram_mb * 1.15)
        return result


def apply_benchmark_to_profile(
    profile: Any,
    benchmark: ModelBenchmark,
    *,
    supported_tasks: tuple[str, ...] | None = None,
    now: datetime | None = None,
    max_age: timedelta = DEFAULT_MAX_AGE,
) -> dict[str, Any]:
    """Attach routing evidence after strict profile/benchmark identity matching."""
    if benchmark.model_id != profile.base_model.identity:
        raise ValueError("benchmark model_id does not match profile base model identity")
    if benchmark.model_revision != profile.base_model.revision:
        raise ValueError("benchmark model_revision does not match profile base model revision")
    profile_metadata = getattr(profile, "metadata", {}) or {}
    profile_hash = str(profile_metadata.get("model_sha256", "")).lower()
    if profile_hash != benchmark.model_sha256.lower():
        raise ValueError("benchmark model_sha256 does not match profile artifact hash")
    if benchmark.backend != profile.base_model.backend:
        raise ValueError("benchmark backend does not match profile backend")
    if benchmark.quantisation.casefold() != str(profile.quantisation).casefold():
        raise ValueError("benchmark quantisation does not match profile quantisation")
    if benchmark.context_tokens < profile.context_limit:
        raise ValueError("benchmark context is below the profile context limit")
    if profile.adapter.requirement.value != "none":
        if benchmark.adapter_id != profile.adapter.identity:
            raise ValueError("benchmark adapter identity does not match profile")
        if benchmark.adapter_revision != profile.adapter.revision:
            raise ValueError("benchmark adapter revision does not match profile")
    evidence = benchmark
    if supported_tasks is not None:
        evidence = ModelBenchmark.from_dict({
            **benchmark.to_dict(),
            "supported_tasks": list(supported_tasks),
        })
    routing = evidence.routing_metadata(now=now, max_age=max_age)
    profile.metadata = {**dict(profile_metadata), "routing": routing}
    return routing
