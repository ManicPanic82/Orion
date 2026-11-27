"""Learning pipeline domain models for Orion Evolution."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class TrainingStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PromotionStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    ROLLED_BACK = "rolled_back"


@dataclass(slots=True)
class DatasetExample:
    example_id: str = field(default_factory=lambda: str(uuid4()))
    source_experience_id: str = ""
    input: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "example_id": self.example_id,
            "source_experience_id": self.source_experience_id,
            "input": dict(self.input),
            "output": dict(self.output),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DatasetExample:
        """Rehydrate a stored example; malformed payloads fail closed."""
        if not isinstance(data, dict):
            raise ValueError("stored dataset example is not an object")
        payloads = (data.get("input", {}), data.get("output", {}), data.get("metadata", {}))
        if not all(isinstance(value, dict) for value in payloads):
            raise ValueError("stored dataset example has invalid payloads")
        return cls(
            example_id=str(data["example_id"]),
            source_experience_id=str(data.get("source_experience_id", "")),
            input=payloads[0],
            output=payloads[1],
            metadata=payloads[2],
        )


def _string_list(data: dict[str, Any], key: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"stored dataset has invalid {key}")
    return list(value)


@dataclass(slots=True)
class DatasetVersion:
    dataset_id: str = field(default_factory=lambda: str(uuid4()))
    version: str = "1"
    builder_version: str = "1.0"
    format: str = "jsonl"
    schema: str = "orion.conversational.v1"
    examples: list[DatasetExample] = field(default_factory=list)
    source_experience_ids: list[str] = field(default_factory=list)
    review_approvals: list[str] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)
    split_strategy: str = "held_out_10"
    train_ids: list[str] = field(default_factory=list)
    eval_ids: list[str] = field(default_factory=list)
    checksum: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    immutable: bool = True

    def compute_checksum(self) -> str:
        payload = json.dumps([e.as_dict() for e in self.examples], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def as_manifest(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "version": self.version,
            "builder_version": self.builder_version,
            "format": self.format,
            "schema": self.schema,
            "example_count": len(self.examples),
            "source_experience_ids": list(self.source_experience_ids),
            "review_approvals": list(self.review_approvals),
            "exclusions": list(self.exclusions),
            "split_strategy": self.split_strategy,
            "train_count": len(self.train_ids),
            "eval_count": len(self.eval_ids),
            "checksum": self.checksum,
            "created_at": self.created_at,
            "immutable": self.immutable,
        }

    def as_dict(self) -> dict[str, Any]:
        """Full durable record (manifest alone is not sufficient to rehydrate)."""
        return {
            "dataset_id": self.dataset_id,
            "version": self.version,
            "builder_version": self.builder_version,
            "format": self.format,
            "schema": self.schema,
            "examples": [example.as_dict() for example in self.examples],
            "source_experience_ids": list(self.source_experience_ids),
            "review_approvals": list(self.review_approvals),
            "exclusions": list(self.exclusions),
            "split_strategy": self.split_strategy,
            "train_ids": list(self.train_ids),
            "eval_ids": list(self.eval_ids),
            "checksum": self.checksum,
            "created_at": self.created_at,
            "immutable": bool(self.immutable),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DatasetVersion:
        """Rehydrate a stored dataset version; malformed fields fail closed."""
        if not isinstance(data, dict):
            raise ValueError("stored dataset is not an object")
        examples = data.get("examples", [])
        if not isinstance(examples, list):
            raise ValueError("stored dataset has invalid examples")
        return cls(
            dataset_id=str(data["dataset_id"]),
            version=str(data.get("version", "1")),
            builder_version=str(data.get("builder_version", "")),
            format=str(data.get("format", "jsonl")),
            schema=str(data.get("schema", "")),
            examples=[DatasetExample.from_dict(item) for item in examples],
            source_experience_ids=_string_list(data, "source_experience_ids"),
            review_approvals=_string_list(data, "review_approvals"),
            exclusions=_string_list(data, "exclusions"),
            split_strategy=str(data.get("split_strategy", "")),
            train_ids=_string_list(data, "train_ids"),
            eval_ids=_string_list(data, "eval_ids"),
            checksum=str(data.get("checksum", "")),
            created_at=str(data.get("created_at", "")),
            immutable=bool(data.get("immutable", True)),
        )

    def to_jsonl(self) -> str:
        lines = []
        for ex in self.examples:
            lines.append(
                json.dumps(
                    {
                        "input": ex.input,
                        "output": ex.output,
                        "source_experience_id": ex.source_experience_id,
                    }
                )
            )
        return "\n".join(lines)


@dataclass(slots=True)
class TrainingRun:
    run_id: str = field(default_factory=lambda: str(uuid4()))
    dataset_id: str = ""
    dataset_version: str = ""
    base_model_revision: str = ""
    trainer_version: str = "mock-trainer-1.0"
    config: dict[str, Any] = field(default_factory=dict)
    status: TrainingStatus = TrainingStatus.QUEUED
    output_path: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "dataset_id": self.dataset_id,
            "dataset_version": self.dataset_version,
            "base_model_revision": self.base_model_revision,
            "trainer_version": self.trainer_version,
            "config": dict(self.config),
            "status": self.status.value,
            "output_path": self.output_path,
            "metrics": dict(self.metrics),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrainingRun:
        """Rehydrate a stored training run; malformed fields fail closed."""
        if not isinstance(data, dict):
            raise ValueError("stored training run is not an object")
        config, metrics = data.get("config", {}), data.get("metrics", {})
        if not isinstance(config, dict) or not isinstance(metrics, dict):
            raise ValueError("stored training run has invalid config or metrics")
        return cls(
            run_id=str(data["run_id"]),
            dataset_id=str(data.get("dataset_id", "")),
            dataset_version=str(data.get("dataset_version", "")),
            base_model_revision=str(data.get("base_model_revision", "")),
            trainer_version=str(data.get("trainer_version", "")),
            config=config,
            status=TrainingStatus(str(data["status"])),
            output_path=str(data.get("output_path", "")),
            metrics=metrics,
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            error=data.get("error"),
        )


@dataclass(slots=True)
class EvaluationResult:
    evaluation_id: str = field(default_factory=lambda: str(uuid4()))
    candidate_profile_id: str = ""
    baseline_profile_id: str = ""
    benchmark_version: str = "1.0"
    metrics: dict[str, Any] = field(default_factory=dict)
    passed: bool = False
    details: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return {
            "evaluation_id": self.evaluation_id,
            "candidate_profile_id": self.candidate_profile_id,
            "baseline_profile_id": self.baseline_profile_id,
            "benchmark_version": self.benchmark_version,
            "metrics": dict(self.metrics),
            "passed": self.passed,
            "details": self.details,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EvaluationResult:
        """Rehydrate a stored evaluation; malformed fields fail closed."""
        if not isinstance(data, dict):
            raise ValueError("stored evaluation is not an object")
        metrics = data.get("metrics", {})
        if not isinstance(metrics, dict):
            raise ValueError("stored evaluation has invalid metrics")
        return cls(
            evaluation_id=str(data["evaluation_id"]),
            candidate_profile_id=str(data.get("candidate_profile_id", "")),
            baseline_profile_id=str(data.get("baseline_profile_id", "")),
            benchmark_version=str(data.get("benchmark_version", "")),
            metrics=metrics,
            passed=bool(data["passed"]),
            details=str(data.get("details", "")),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(slots=True)
class PromotionRecord:
    promotion_id: str = field(default_factory=lambda: str(uuid4()))
    candidate_profile_id: str = ""
    previous_profile_id: str | None = None
    status: PromotionStatus = PromotionStatus.PENDING
    approver: str | None = None
    approved_at: str | None = None
    rollback_profile_id: str | None = None
    details: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "promotion_id": self.promotion_id,
            "candidate_profile_id": self.candidate_profile_id,
            "previous_profile_id": self.previous_profile_id,
            "status": self.status.value,
            "approver": self.approver,
            "approved_at": self.approved_at,
            "rollback_profile_id": self.rollback_profile_id,
            "details": self.details,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PromotionRecord:
        """Rehydrate a stored promotion; malformed fields fail closed."""
        if not isinstance(data, dict):
            raise ValueError("stored promotion is not an object")
        return cls(
            promotion_id=str(data["promotion_id"]),
            candidate_profile_id=str(data.get("candidate_profile_id", "")),
            previous_profile_id=data.get("previous_profile_id"),
            status=PromotionStatus(str(data["status"])),
            approver=data.get("approver"),
            approved_at=data.get("approved_at"),
            rollback_profile_id=data.get("rollback_profile_id"),
            details=str(data.get("details", "")),
        )
