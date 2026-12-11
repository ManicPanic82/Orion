"""Explicit, user-confirmed web access for Resident AI conversations.

The chat model cannot call tools by itself. This module recognises an explicit
web request in the *user's* message, so deterministic application code - not
model output - decides what would run. The conversation asks for confirmation
before anything leaves the machine, and execution still goes through the same
capability executor and Permission Gateway as the task pipeline.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

__all__ = [
    "MAX_WEB_CONTEXT_CHARS",
    "WEB_CONFIRM_SUFFIX",
    "WEB_CONFIRM_TTL_S",
    "WebRequest",
    "confirmation_message",
    "detect_web_request",
    "format_web_context",
    "is_affirmative",
    "is_negative",
]

MAX_WEB_CONTEXT_CHARS = 3_000

#: How long a chat web request stays confirmable before Core drops it.
WEB_CONFIRM_TTL_S = 120.0
#: Stable suffix the UI uses to offer Allow/Deny for a pending request.
WEB_CONFIRM_SUFFIX = 'Reply "yes" to allow it, or "no" to cancel.'

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_TRAILING_URL_PUNCTUATION = ".,;:!?)]}'\""

_SEARCH_PATTERNS = (
    re.compile(
        r"(?i)^\s*(?:please\s+)?(?:can you\s+|could you\s+)?search\s+"
        r"(?:the\s+)?(?:web|internet|online)\s+for\s+(?P<query>.+)$"
    ),
    re.compile(
        r"(?i)^\s*(?:please\s+)?(?:can you\s+|could you\s+)?web\s+search\s+"
        r"(?:for\s+)?(?P<query>.+)$"
    ),
    re.compile(
        r"(?i)^\s*(?:please\s+)?(?:can you\s+|could you\s+)?(?:look up|find)\s+"
        r"(?P<query>.+?)\s+(?:(?:on|in)\s+(?:the\s+)?(?:web|internet|online)|online)$"
    ),
)

_AFFIRMATIVE = frozenset(
    {
        "yes",
        "y",
        "yeah",
        "yep",
        "sure",
        "ok",
        "okay",
        "allow",
        "approve",
        "proceed",
        "go ahead",
        "do it",
        "yes please",
        "please do",
    }
)
_NEGATIVE = frozenset({"no", "n", "nope", "cancel", "deny", "stop", "don't", "do not"})


@dataclass(frozen=True, slots=True)
class WebRequest:
    """A detected, not yet authorised web capability request."""

    capability_id: str
    arguments: dict[str, Any]
    summary: str


def confirmation_message(request: WebRequest) -> str:
    """The one confirmation text Core and the UI both understand."""
    return f"I can {request.summary}. {WEB_CONFIRM_SUFFIX}"


def detect_web_request(text: str) -> WebRequest | None:
    """Return the explicit web request in ``text``, or ``None``.

    Only explicit phrasing counts: a URL, or an imperative search phrase. A
    passing mention of the web never triggers network access.
    """
    message = str(text or "").strip()
    if not message:
        return None
    url_match = _URL_RE.search(message)
    if url_match is not None:
        url = url_match.group(0).rstrip(_TRAILING_URL_PUNCTUATION)
        return WebRequest(
            capability_id="web.fetch",
            arguments={"url": url},
            summary=f"fetch {url}",
        )
    for pattern in _SEARCH_PATTERNS:
        match = pattern.match(message)
        if match is not None:
            query = match.group("query").strip().rstrip(".")
            if query:
                return WebRequest(
                    capability_id="web.search",
                    arguments={"query": query, "max_results": 5},
                    summary=f'search the web for "{query}"',
                )
    return None


def _normalized(text: str) -> str:
    return " ".join(str(text or "").lower().replace("’", "'").split()).rstrip(".!?")


def is_affirmative(text: str) -> bool:
    """True only for an unambiguous short approval."""
    return _normalized(text) in _AFFIRMATIVE


def is_negative(text: str) -> bool:
    """True only for an unambiguous short refusal."""
    return _normalized(text) in _NEGATIVE


def format_web_context(
    capability_id: str, output: dict[str, Any], *, max_chars: int = MAX_WEB_CONTEXT_CHARS
) -> str:
    """Render a capability result as bounded, provenance-labelled prompt context."""
    if capability_id == "web.search":
        query = str(output.get("query", ""))
        results = output.get("results") or []
        lines = [f'Web search results for "{query}":']
        for index, item in enumerate(results, start=1):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "")).strip()
            url = str(item.get("url", "")).strip()
            snippet = str(item.get("snippet", "")).strip()
            lines.append(f"{index}. {title}")
            if url:
                lines.append(f"   URL: {url}")
            if snippet:
                lines.append(f"   {snippet}")
        if len(lines) == 1:
            lines.append("(no results)")
        text = "\n".join(lines)
    elif capability_id == "web.fetch":
        url = str(output.get("url", ""))
        status = output.get("status_code", "")
        truncated = " (truncated)" if output.get("truncated") else ""
        content = str(output.get("content", "")).strip()
        text = f"Web page {url} (HTTP {status}){truncated}:\n{content}"
    else:
        text = f"Web capability {capability_id} returned: {output}"
    if len(text) > max_chars:
        text = text[: max(0, max_chars - 3)].rstrip() + "..."
    return text
