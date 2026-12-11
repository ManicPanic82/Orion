"""Deterministic task proposals for Resident AI conversations.

The chat model never decides to run a tool. An explicit user request is matched
by deterministic patterns and validated against the capability registry. The
user confirms before anything executes: read-only capabilities run inline
through the executor, while side-effecting ones go through the durable task
pipeline with its plan approval.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from orion.capabilities.models import IdempotencyClass

__all__ = [
    "TASK_CONFIRM_SUFFIX",
    "TaskProposal",
    "detect_task_proposal",
    "format_pipeline_context",
    "format_task_context",
    "plan_preview",
]

TASK_CONFIRM_SUFFIX = 'Reply "yes" to allow the task, or "no" to cancel.'

_MAX_CONTEXT_CHARS = 2_000

_TASK_PATTERNS: tuple[
    tuple[re.Pattern[str], str, Callable[[re.Match[str]], dict[str, Any]]], ...
] = (
    (
        re.compile(
            r"(?i)^\s*(?:please\s+|can you\s+|could you\s+)?list\s+(?:the\s+)?files"
            r"(?:\s+(?:in|under)\s+(?P<path>.+))?\s*$"
        ),
        "fs.list_directory",
        lambda match: {"path": (match.group("path") or ".").strip()},
    ),
    (
        re.compile(r"(?i)\b(?:system info|disk space|cpu count|what time is it)\b"),
        "desktop.system_info",
        lambda _match: {},
    ),
    (
        re.compile(
            r"(?i)^\s*(?:please\s+)?(?:notify me|show (?:a )?notification|remind me)"
            r"(?:\s+(?:that|to|about))?\s*(?P<message>.+)$"
        ),
        "desktop.notify",
        lambda match: {"title": "Orion", "message": match.group("message").strip()},
    ),
)


@dataclass(frozen=True, slots=True)
class TaskProposal:
    """A detected, not yet authorised task."""

    request: str
    capability_id: str
    arguments: dict[str, Any]
    read_only: bool


def _capability(registry: Any, capability_id: str) -> Any | None:
    try:
        return registry.get(capability_id)
    except (KeyError, AttributeError):
        return None


def detect_task_proposal(text: str, registry: Any) -> TaskProposal | None:
    """Return an explicit task from ``text``, or ``None``."""
    message = str(text or "").strip()
    if not message:
        return None
    for pattern, capability_id, arguments in _TASK_PATTERNS:
        match = pattern.match(message)
        if match is None:
            continue
        capability = _capability(registry, capability_id)
        if capability is None or not getattr(capability, "available", True):
            return None
        return TaskProposal(
            request=message,
            capability_id=capability_id,
            arguments=arguments(match),
            read_only=capability.idempotency is IdempotencyClass.READ_ONLY,
        )
    return None


def plan_preview(steps: Any) -> str:
    """Render task steps for an inline plan review without file contents."""
    lines: list[str] = []
    for step in steps:
        raw_input = getattr(step, "input", {}) or {}
        if isinstance(raw_input, dict):
            visible = {key: value for key, value in raw_input.items() if key != "content"}
        else:
            visible = raw_input
        lines.append(
            f"- {getattr(step, 'capability_id', '')} "
            f"(risk {getattr(step, 'risk', 'unknown')}): {visible}"
        )
    return "\n".join(lines) or "(no steps)"


def format_task_context(
    results: list[tuple[str, Any]], *, max_chars: int = _MAX_CONTEXT_CHARS
) -> str:
    """Render executed step outputs as bounded, provenance-labelled context."""
    lines = [f"{capability_id} returned: {output}" for capability_id, output in results]
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max(0, max_chars - 3)].rstrip() + "..."
    return text


def format_pipeline_context(task: Any, *, max_chars: int = _MAX_CONTEXT_CHARS) -> str:
    """Render a finished task's summary and step outputs as bounded context."""
    state = getattr(getattr(task, "state", None), "value", "")
    lines = [f"Task {getattr(task, 'task_id', '')} finished with state {state}."]
    summary = str(getattr(task, "result_summary", "") or "")
    if summary:
        lines.append(summary)
    for step in getattr(task, "steps", ()) or ():
        output = getattr(step, "output", None)
        if output is not None:
            lines.append(f"{getattr(step, 'capability_id', '')} returned: {output}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max(0, max_chars - 3)].rstrip() + "..."
    return text
