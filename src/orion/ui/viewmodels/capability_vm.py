"""Qt-free capability matrix and provider diagnostics view model."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["CapabilityRow", "CapabilityMatrixViewModel"]


def _stt_detail() -> str:
    """Name the actual STT runtime instead of a generic Whisper label."""
    try:
        from orion.voice.providers_windows import stt_runtime_name

        runtime = stt_runtime_name()
    except Exception:  # noqa: BLE001 - diagnostics must not break the matrix
        runtime = ""
    if runtime == "faster-whisper":
        return "faster-whisper (CTranslate2) adapter."
    if runtime == "openai-whisper":
        return "openai-whisper adapter."
    return "Local STT adapter."


@dataclass(frozen=True, slots=True)
class CapabilityRow:
    name: str
    status: str
    detail: str

    def display(self) -> str:
        return f"{self.name}: {self.status}\n  {self.detail}"


class CapabilityMatrixViewModel:
    """Describe actual wiring, never planned or mocked functionality as real."""

    def __init__(self, services: object | None) -> None:
        self._services = services

    def rows(self) -> tuple[CapabilityRow, ...]:
        s = self._services
        if s is None:
            return (CapabilityRow("Core", "UNAVAILABLE", "No in-process Core services."),)
        rows: list[CapabilityRow] = [CapabilityRow("Core", "REAL", "Durable task pipeline.")]

        model = getattr(s, "model_manager", None)
        host = getattr(model, "host", None)
        if getattr(host, "is_mock", False):
            model_status, model_detail = "MOCK", "Mock model host."
        elif getattr(model, "is_ready", False):
            profile = getattr(model, "active_profile", None)
            model_status = "REAL"
            model_detail = f"Loaded profile {getattr(profile, 'profile_id', 'unknown')}."
        else:
            model_status = "UNAVAILABLE"
            model_detail = "Standby host; no model profile configured."
        server = getattr(s, "llama_server", None)
        if server is not None:
            server_status = server.status()
            model_detail += (
                f" Managed llama-server {server_status['state']} at {server_status['endpoint']}."
            )
        rows.append(CapabilityRow("Model runtime", model_status, model_detail))

        planner = getattr(getattr(s, "agent", None), "planner", None)
        if getattr(planner, "is_model_driven", False):
            rows.append(
                CapabilityRow("Planner", "REAL", f"{type(planner).__name__} using the model host.")
            )
        else:
            rows.append(
                CapabilityRow(
                    "Planner",
                    "REAL",
                    f"{type(planner).__name__} deterministic planning; no model inference.",
                )
            )

        memory = getattr(s, "memory_manager", None)
        rows.append(
            CapabilityRow(
                "Memory", "REAL" if memory is not None else "UNAVAILABLE", "SQLite-backed store."
            )
        )

        registry = getattr(s, "capability_registry", None)
        ids = list(getattr(registry, "list_ids", lambda: ())()) if registry is not None else []
        rows.append(
            CapabilityRow(
                "Capabilities",
                "REAL" if ids else "UNAVAILABLE",
                f"{len(ids)} registered capabilities, including workspace filesystem tools.",
            )
        )

        voice = getattr(s, "voice_manager", None)
        if voice is None:
            rows.append(CapabilityRow("Voice", "UNAVAILABLE", "No voice manager."))
        else:
            stt = getattr(voice, "stt", None)
            tts = getattr(voice, "tts", None)
            stt_ok = bool(getattr(stt, "is_available", False))
            tts_ok = bool(getattr(tts, "is_available", False))
            rows.append(
                CapabilityRow(
                    "Voice STT",
                    "REAL" if stt_ok else "UNAVAILABLE",
                    _stt_detail() if stt_ok else "No local STT runtime is importable.",
                )
            )
            rows.append(
                CapabilityRow(
                    "Voice TTS",
                    "REAL" if tts_ok else "UNAVAILABLE",
                    "pyttsx3/SAPI adapter." if tts_ok else "TTS runtime unavailable.",
                )
            )

        delegation = getattr(s, "delegation_manager", None)
        provider = getattr(delegation, "provider", None)
        rows.append(
            CapabilityRow(
                "Delegation",
                "REAL" if getattr(provider, "is_available", False) else "UNAVAILABLE",
                f"{type(provider).__name__}; local model transport."
                if provider is not None
                else "No provider.",
            )
        )

        gaming = getattr(s, "gaming_manager", None)
        session = getattr(gaming, "session", None)
        selected = str(getattr(session, "selected_window", "") or "")
        rows.append(
            CapabilityRow(
                "Gaming",
                "REAL" if selected else "UNAVAILABLE",
                f"Selected window: {selected}" if selected else "No selected window.",
            )
        )

        automation = getattr(s, "automation_service", None)
        rows.append(
            CapabilityRow(
                "Automation",
                "REAL" if automation is not None else "UNAVAILABLE",
                "Approved roots/allowlist configured."
                if automation is not None
                else "Default-deny; no approved roots configured.",
            )
        )

        hardware = getattr(s, "hardware_manager", None)
        rows.append(
            CapabilityRow(
                "Hardware inventory",
                "REAL" if hardware is not None else "UNAVAILABLE",
                "Live inventory via PowerShell/WMI." if hardware is not None else "No manager.",
            )
        )
        return tuple(rows)
