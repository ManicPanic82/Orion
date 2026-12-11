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
        if getattr(planner, "is_mock", False):
            rows.append(
                CapabilityRow(
                    "Planner", "MOCK", f"{type(planner).__name__}; deterministic, no model."
                )
            )
        elif getattr(planner, "is_model_driven", False):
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
                "Memory",
                "REAL" if memory is not None else "UNAVAILABLE",
                "SQLite-backed store." if memory is not None else "No memory manager.",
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
            stt_mock = bool(getattr(stt, "is_mock", False))
            tts_mock = bool(getattr(tts, "is_mock", False))
            stt_ok = bool(getattr(stt, "is_available", False))
            tts_ok = bool(getattr(tts, "is_available", False))
            rows.append(
                CapabilityRow(
                    "Voice STT",
                    "MOCK" if stt_mock else ("REAL" if stt_ok else "UNAVAILABLE"),
                    (
                        "Labelled mock provider; no audio is captured."
                        if stt_mock
                        else _stt_detail()
                        if stt_ok
                        else "No local STT runtime is importable."
                    ),
                )
            )
            rows.append(
                CapabilityRow(
                    "Voice TTS",
                    "MOCK" if tts_mock else ("REAL" if tts_ok else "UNAVAILABLE"),
                    (
                        "Labelled mock provider; no audio is spoken."
                        if tts_mock
                        else getattr(tts, "engine_name", "pyttsx3/SAPI adapter.")
                        if tts_ok
                        else "TTS runtime unavailable."
                    ),
                )
            )

        delegation = getattr(s, "delegation_manager", None)
        provider = getattr(delegation, "provider", None)
        if provider is None:
            delegation_status, delegation_detail = "UNAVAILABLE", "No provider."
        elif getattr(provider, "is_mock", False):
            delegation_status = "MOCK"
            delegation_detail = "Labelled mock provider; returned work is not verified."
        elif getattr(provider, "is_available", False):
            delegation_status = "REAL"
            delegation_detail = f"{type(provider).__name__}; local model transport."
        else:
            delegation_status = "UNAVAILABLE"
            delegation_detail = f"{type(provider).__name__}; provider not available."
        rows.append(CapabilityRow("Delegation", delegation_status, delegation_detail))

        gaming = getattr(s, "gaming_manager", None)
        session = getattr(gaming, "session", None)
        selected = str(getattr(session, "selected_window", "") or "")
        if session is None:
            gaming_status, gaming_detail = "UNAVAILABLE", "No session adapter."
        elif getattr(session, "is_mock", False):
            gaming_status = "MOCK"
            gaming_detail = "Labelled mock session; capture and input are simulated."
        elif selected:
            gaming_status = "REAL"
            gaming_detail = f"Selected window: {selected}"
        else:
            gaming_status = "UNAVAILABLE"
            gaming_detail = "No selected window."
        rows.append(CapabilityRow("Gaming", gaming_status, gaming_detail))

        learning = getattr(s, "learning_manager", None)
        connector = getattr(learning, "connector", None)
        if connector is None:
            learning_status, learning_detail = "UNAVAILABLE", "No trainer connector."
        elif getattr(connector, "is_mock", False):
            learning_status = "MOCK"
            learning_detail = "Mock trainer connector; runs and metrics are simulated."
        elif getattr(connector, "is_available", False):
            learning_status = "REAL"
            learning_detail = f"{type(connector).__name__}; trainer transport configured."
        else:
            learning_status = "UNAVAILABLE"
            learning_detail = "Trainer connector has no transport."
        rows.append(CapabilityRow("Learning", learning_status, learning_detail))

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
