"""Fast, deterministic classification for model routing.

Classification only selects a routing label. It never changes permissions,
executes tools, or alters the user's request. Ambiguous prompts stay general.
"""
from __future__ import annotations

import re

_TASK_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("coding", (
        r"\b(write|implement|debug|fix|refactor|review|explain)\b.{0,50}\b(code|script|function|class|bug|exception|api|program)\b",
        r"\b(python|powershell|javascript|typescript|rust|java|kotlin|sql)\b",
        r"\b(stack trace|traceback|compile error|unit test|pull request|codebase)\b",
    )),
    ("research", (
        r"\b(research|investigate|look up|find sources|compare studies|latest information)\b",
        r"\b(cite|citations|source|evidence|peer.reviewed)\b",
    )),
    ("reasoning", (
        r"\b(reason through|work through|solve|derive|prove|analyse|analyze|evaluate trade.off)\b",
        r"\b(step by step|multi.step problem|logic puzzle|root cause)\b",
    )),
    ("summarization", (
        r"\b(summarise|summarize|condense|key points|tl;dr|executive summary)\b",
    )),
)


def classify_task(prompt: str, explicit_task: str | None = None) -> str:
    """Return a supported routing label, preferring explicit validated intent."""
    if explicit_task is not None:
        label = explicit_task.strip().lower()
        if label in {"coding", "research", "reasoning", "summarization", "general"}:
            return label
    text = " ".join(str(prompt).lower().split())
    if not text:
        return "general"
    matches = [
        (label, sum(bool(re.search(pattern, text)) for pattern in patterns))
        for label, patterns in _TASK_PATTERNS
    ]
    matches = [(label, score) for label, score in matches if score]
    if not matches:
        return "general"
    matches.sort(key=lambda item: (-item[1], item[0]))
    if len(matches) > 1 and matches[0][1] == matches[1][1]:
        return "general"
    return matches[0][0]
