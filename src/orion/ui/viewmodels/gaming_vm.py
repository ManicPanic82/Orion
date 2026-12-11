"""Qt-free view model for the Gaming page (Phase 14).

Capture and input state come from a duck-typed gaming manager and, when one is
injected, a real selected-window session. A manager alone cannot verify capture:
without a real, available adapter and a selected window the page reports
UNAVAILABLE. A mock session is labelled as mock and never shown as active real
capture. Episode rows show recorded rewards and metrics only; observation image
data and notes are not displayed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from orion.ui.viewmodels.service_lookup import (
    GAMING_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)

__all__ = ["GamingEpisodeRow", "GamingRow", "GamingSnapshot", "GamingViewModel"]

_MAX_TEXT = 160
_SENSITIVE = ("token", "secret", "password", "credential", "prompt", "objective", "auth", "api_key")
_SESSION_SERVICE_NAMES = ("gaming_session",)
_MOCK = "MOCK"
_UNAVAILABLE = "UNAVAILABLE"
_OPERATIONAL = "OPERATIONAL"


def _text(value: Any, limit: int = _MAX_TEXT) -> str:
    if value is None:
        return ""
    try:
        raw = getattr(value, "value", value)
    except Exception:
        raw = value
    text = " ".join(str(raw).split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _call(obj: Any, name: str) -> Any:
    method = _attr(obj, name)
    if not callable(method):
        return None
    try:
        return method()
    except Exception as exc:
        return f"__error__:{_text(exc)}"


def _number(value: Any) -> str:
    if value is None:
        return "not reported"
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return _text(value, 30) or "not reported"


def _short(identifier: str) -> str:
    return identifier[:8] if identifier else "(unknown)"


def _summary(value: Any) -> str:
    if not isinstance(value, Mapping):
        return _text(value, 80)
    parts: list[str] = []
    for key, item in list(value.items())[:3]:
        name = _text(key, 24) or "?"
        if any(word in name.lower() for word in _SENSITIVE):
            parts.append(f"{name}=<redacted>")
        else:
            parts.append(f"{name}={_text(item, 40)}")
    return "; ".join(parts)


@dataclass(frozen=True, slots=True)
class GamingRow:
    """One bounded diagnostic line about the adapter or session."""

    label: str
    state: str
    detail: str = ""

    def display(self) -> str:
        line = f"{self.label}: {self.state or '-'}"
        return f"{line}\n  {self.detail}" if self.detail else line


@dataclass(frozen=True, slots=True)
class GamingEpisodeRow:
    """A recorded episode's outcome, never its raw observations."""

    episode_id: str
    reward: str
    observations: int
    actions: int
    success: str

    def display(self) -> str:
        return (
            f"{_short(self.episode_id)}  reward={self.reward}  "
            f"observations={self.observations}  actions={self.actions}\n"
            f"  success={self.success or 'not recorded'}"
        )


@dataclass(frozen=True, slots=True)
class GamingSnapshot:
    status: str
    reason: str
    rows: tuple[GamingRow, ...]
    episodes: tuple[GamingEpisodeRow, ...]


class GamingViewModel:
    """Reads gaming state without claiming unverified capture or input."""

    def __init__(self, services: Any = None, session: Any = None) -> None:
        self._services = services
        self._manager = service_from_services(services, GAMING_SERVICE_NAMES)
        self._session = session or service_from_services(services, _SESSION_SERVICE_NAMES)

    @classmethod
    def from_provider(cls, provider: Any, session: Any = None) -> GamingViewModel:
        return cls(services_from_provider(provider), session)

    @property
    def is_connected(self) -> bool:
        return self._manager is not None or self._session is not None

    def snapshot(self) -> GamingSnapshot:
        if not self.is_connected:
            if self._services is None:
                reason = "No Core services are connected. Gaming state is unavailable."
            else:
                reason = (
                    "Core services do not expose a gaming manager or real session. "
                    "Capture state is unavailable."
                )
            return GamingSnapshot(_UNAVAILABLE, reason, (), ())

        source = self._manager if self._manager is not None else self._session
        selected = _text(_attr(source, "selected_window"), 120)
        foreground = _text(_attr(source, "foreground_window"), 120)
        capture_state = _text(_attr(source, "capture_state"), 60) or "not reported"

        reasons: list[str] = []
        if not selected:
            reasons.append("No game window is selected; capture and input are unavailable.")
        reasons.extend(self._adapter_reasons())

        episodes, read_error = self._read_episodes()
        if read_error:
            reasons.append(read_error)

        rows = self._state_rows(selected, foreground, capture_state)
        if reasons:
            return GamingSnapshot(_UNAVAILABLE, " ".join(reasons), rows, episodes)
        return GamingSnapshot(_OPERATIONAL, "", rows, episodes)

    # -- internals ---------------------------------------------------------

    def _adapter_reasons(self) -> tuple[str, ...]:
        session = self._session
        if session is None:
            return (
                "No real gaming session adapter is configured; capture and input are not verified.",
            )
        if bool(_attr(session, "is_mock", False)):
            return ("MOCK gaming session: capture and input are not real.",)
        available = _attr(session, "is_available")
        reason = _text(_attr(session, "unavailable_reason"), 120)
        last_error = _text(_attr(session, "last_error"), 120)
        if available is None:
            return ("Gaming adapter does not report availability; fail closed.",)
        if available is False or (reason and available is not True):
            detail = reason or last_error or "adapter reported unavailable"
            return (f"Gaming adapter is unavailable: {detail}.",)
        return ()

    def _state_rows(
        self, selected: str, foreground: str, capture_state: str
    ) -> tuple[GamingRow, ...]:
        session = self._session
        is_mock = bool(_attr(session, "is_mock", False))
        if session is None:
            adapter = "not configured"
        elif is_mock:
            adapter = "MOCK (not a real adapter)"
        elif _attr(session, "is_available") is True:
            adapter = "real adapter configured"
        else:
            adapter = "real adapter unavailable"

        scope = ""
        if selected and foreground and foreground != selected:
            scope = "foreground differs from the selected window; input is blocked"

        # Prefer the real session's scope check; fall back to the manager when
        # the injected session does not implement the diagnostic method.
        action_source = session
        if not callable(_attr(action_source, "is_action_allowed")):
            action_source = self._manager
        allowed = _call(action_source, "is_action_allowed")
        if isinstance(allowed, str) and allowed.startswith("__error__:"):
            actions = "unknown"
            scope = f"action check failed: {allowed[10:]}"
        elif callable(_attr(action_source, "is_action_allowed")):
            actions = "yes" if bool(allowed) else "no"
        else:
            actions = "not available without a real adapter" if session is None else "unknown"

        delivered = _call(session, "delivered_actions")
        delivered_text = "not reported"
        delivered_count = _attr(session, "delivered_action_count")
        if delivered_count is not None:
            delivered_text = str(int(delivered_count))
        elif isinstance(delivered, (list, tuple)):
            delivered_text = str(len(delivered))
        elif isinstance(delivered, str) and delivered.startswith("__error__:"):
            delivered_text = "unreadable"

        capture_detail = ""
        if session is None or is_mock:
            capture_detail = "not verified by a real adapter"
        elif scope:
            capture_detail = scope
        rows = [
            GamingRow("Selected window", selected or "not configured"),
            GamingRow("Foreground window", foreground or "not reported", scope),
            GamingRow("Capture state", capture_state, capture_detail),
            GamingRow("Actions allowed", actions),
            GamingRow("Delivered actions", delivered_text),
            GamingRow("Adapter", adapter),
        ]
        return tuple(rows)

    def _read_episodes(self) -> tuple[tuple[GamingEpisodeRow, ...], str]:
        if self._manager is None:
            return (), ""
        try:
            records = self._manager.list_episodes()
        except Exception as exc:
            return (), f"Gaming episodes could not be read: {_text(exc)}"
        if records is None:
            return (), ""
        rows: list[GamingEpisodeRow] = []
        try:
            for item in records:
                observations = _attr(item, "observations", ())
                actions = _attr(item, "actions", ())
                observation_count = _attr(item, "observation_count")
                action_count = _attr(item, "action_count")
                if observation_count is None or action_count is None:
                    try:
                        observation_count = len(observations)
                        action_count = len(actions)
                    except TypeError:
                        observation_count = 0
                        action_count = 0
                rows.append(
                    GamingEpisodeRow(
                        episode_id=_text(_attr(item, "episode_id")),
                        reward=_number(_attr(item, "reward")),
                        observations=int(observation_count),
                        actions=int(action_count),
                        success=_summary(_attr(item, "success_metrics")),
                    )
                )
        except TypeError as exc:
            return (), f"Gaming episode records could not be read: {_text(exc)}"
        return tuple(rows), ""
