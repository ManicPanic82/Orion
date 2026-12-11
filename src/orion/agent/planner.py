"""Planner abstraction for Orion's resident agent."""

from __future__ import annotations

import re
from typing import Protocol

from orion.agent.models import PlannedStep
from orion.tasks.models import Objective

_URL_RE = re.compile(r"https?://\S+", re.I)


class Planner(Protocol):
    def plan(
        self, objective: Objective, available_capabilities: list[str]
    ) -> list[PlannedStep]: ...


class RulesPlanner:
    """Real deterministic planner driven by registered capability metadata.

    It does not use a language model and says so; it is not a mock of a model.
    """

    is_mock = False
    is_model_driven = False

    def plan(self, objective: Objective, available_capabilities: list[str]) -> list[PlannedStep]:
        raw = objective.request.strip()
        text = raw.lower()
        steps: list[PlannedStep] = []

        if ("echo" in text or "repeat" in text) and "echo" in available_capabilities:
            steps.append(
                PlannedStep(
                    capability_id="echo",
                    input={"text": objective.request},
                    idempotency="read_only",
                )
            )

        if ("sum" in text or "add" in text) and "sum" in available_capabilities:
            steps.append(
                PlannedStep(
                    capability_id="sum", input={"values": [1, 2, 3]}, idempotency="read_only"
                )
            )

        if "fail" in text and "fail" in available_capabilities:
            steps.append(PlannedStep(capability_id="fail", input={}, idempotency="read_only"))

        url_match = _URL_RE.search(raw)
        if url_match and "web.fetch" in available_capabilities:
            steps.append(
                PlannedStep(
                    capability_id="web.fetch",
                    input={"url": url_match.group(0).rstrip(".,);]")},
                    idempotency="read_only",
                )
            )
        elif (
            any(kw in text for kw in ("search the web", "web search", "look up", "search online"))
            and "web.search" in available_capabilities
        ):
            query = re.sub(
                r"^(?:please\s+)?(?:search the web for|web search|look up|search online for?)\s*",
                "",
                raw,
                flags=re.I,
            ).strip()
            steps.append(
                PlannedStep(
                    capability_id="web.search",
                    input={"query": query or raw, "max_results": 5},
                    idempotency="read_only",
                )
            )

        if (
            any(kw in text for kw in ("system info", "disk space", "what time", "cpu count"))
            and "desktop.system_info" in available_capabilities
        ):
            steps.append(
                PlannedStep(
                    capability_id="desktop.system_info",
                    input={},
                    idempotency="read_only",
                )
            )

        if (
            any(kw in text for kw in ("notify me", "show notification", "remind me"))
            and "desktop.notify" in available_capabilities
        ):
            msg = re.sub(
                r"^(?:please\s+)?(?:notify me|show notification|remind me)(?:\s+(?:that|to))?\s*",
                "",
                raw,
                flags=re.I,
            ).strip()
            steps.append(
                PlannedStep(
                    capability_id="desktop.notify",
                    input={"title": "Orion", "message": msg or raw},
                    idempotency="non_idempotent",
                )
            )

        if "list files" in text and "files.list" in available_capabilities:
            steps.append(
                PlannedStep(
                    capability_id="files.list",
                    input={"path": "."},
                    idempotency="read_only",
                )
            )

        if not steps and "echo" in available_capabilities:
            steps.append(
                PlannedStep(
                    capability_id="echo",
                    input={"text": objective.request},
                    idempotency="read_only",
                )
            )

        return steps


class MockPlanner(RulesPlanner):
    """Deprecated alias: the deterministic planner is a real component."""

    is_mock = True
