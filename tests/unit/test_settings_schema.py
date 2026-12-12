"""Schema-level tests for the versioned settings document."""

from __future__ import annotations

import pytest

from orion.config.settings import (
    SCHEMA_VERSION,
    CloseAction,
    Settings,
    Severity,
)


def test_defaults_are_valid_and_round_trip() -> None:
    settings = Settings()
    assert settings.validate() == []

    restored, problems = Settings.from_dict(settings.to_dict())
    assert problems == []
    assert restored.to_dict() == settings.to_dict()


def test_default_document_has_expected_shape() -> None:
    payload = Settings().to_dict()
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["window"]["close_action"] == CloseAction.MINIMISE_TO_TRAY.value
    assert payload["console"]["min_severity"] == Severity.INFO.value
    assert payload["startup"] == {"enabled": False, "prompted": False}
    assert payload["ui"] == {"tray_notice_shown": False, "auto_model_routing": False}
    assert payload["voice"] == {
        "tts_voice": "af_sarah",
        "push_to_talk_hotkey": "",
        "tts_speed": 1.0,
    }
    assert payload["trainer"] == {
        "unsloth_model": "",
        "unsloth_executable": "",
        "unsloth_output_root": "",
    }


def test_trainer_preferences_round_trip_and_reject_invalid_values() -> None:
    settings = Settings()
    settings.trainer.unsloth_model = "unsloth/Qwen2.5-0.5B-Instruct"
    settings.trainer.unsloth_executable = r"C:\Unsloth\unsloth.exe"
    settings.trainer.unsloth_output_root = r"C:\OrionTraining\runs"

    restored, problems = Settings.from_dict(settings.to_dict())
    assert problems == []
    assert restored.trainer == settings.trainer

    fallback, problems = Settings.from_dict(
        {
            "schema_version": SCHEMA_VERSION,
            "trainer": {
                "unsloth_model": 7,
                "unsloth_executable": "x" * 1025,
            },
        }
    )
    assert fallback.trainer.unsloth_model == ""
    assert fallback.trainer.unsloth_executable == ""
    assert any("trainer.unsloth_model" in problem for problem in problems)
    assert any("trainer.unsloth_executable" in problem for problem in problems)


def test_voice_preference_round_trips_and_rejects_invalid_values() -> None:
    settings = Settings()
    settings.voice.tts_voice = "am_adam"
    settings.voice.push_to_talk_hotkey = "ctrl+shift+space"
    settings.voice.tts_speed = 1.25
    restored, problems = Settings.from_dict(settings.to_dict())
    assert problems == []
    assert restored.voice.tts_voice == "am_adam"
    assert restored.voice.push_to_talk_hotkey == "ctrl+shift+space"
    assert restored.voice.tts_speed == 1.25

    fallback, problems = Settings.from_dict(
        {"schema_version": SCHEMA_VERSION, "voice": {"tts_voice": ""}}
    )
    assert fallback.voice.tts_voice == "af_sarah"
    assert any("voice.tts_voice" in problem for problem in problems)


def test_enum_values_are_persisted_as_plain_strings() -> None:
    payload = Settings().to_dict()
    assert type(payload["window"]["close_action"]) is str
    assert type(payload["console"]["min_severity"]) is str


@pytest.mark.parametrize(
    ("field", "value", "fragment"),
    [
        ("width", 100, "outside 900..10000"),
        ("height", 10_001, "outside 600..10000"),
        ("width", "wide", "expected an integer"),
        ("maximized", "yes", "expected a boolean"),
    ],
)
def test_invalid_window_values_fall_back_and_report(
    field: str, value: object, fragment: str
) -> None:
    raw = {"schema_version": SCHEMA_VERSION, "window": {field: value}}
    settings, problems = Settings.from_dict(raw)

    assert any(fragment in problem for problem in problems), problems
    assert settings.window.width == 1440
    assert settings.window.height == 900
    assert settings.window.maximized is False
    assert settings.validate() == []


def test_unknown_page_falls_back_to_command_centre() -> None:
    raw = {"schema_version": SCHEMA_VERSION, "navigation": {"active_page": "nonexistent"}}
    settings, problems = Settings.from_dict(raw)

    assert settings.navigation.active_page == "command_centre"
    assert any("not a known destination" in problem for problem in problems)


def test_unknown_enum_value_falls_back() -> None:
    raw = {
        "schema_version": SCHEMA_VERSION,
        "console": {"min_severity": "TRACE"},
        "window": {"close_action": "explode"},
    }
    settings, problems = Settings.from_dict(raw)

    assert settings.console.min_severity is Severity.INFO
    assert settings.window.close_action is CloseAction.MINIMISE_TO_TRAY
    assert sum("is not one of" in problem for problem in problems) == 2


def test_ui_scale_range_is_enforced() -> None:
    settings, problems = Settings.from_dict(
        {"schema_version": SCHEMA_VERSION, "appearance": {"ui_scale": 9.5}}
    )
    assert settings.appearance.ui_scale == 1.0
    assert any("outside 0.8..2.0" in problem for problem in problems)


def test_section_that_is_not_an_object_uses_defaults() -> None:
    settings, problems = Settings.from_dict({"schema_version": SCHEMA_VERSION, "console": "nope"})

    assert settings.console.expanded is True
    assert any("expected an object" in problem for problem in problems)


def test_validate_reports_constructed_inconsistencies() -> None:
    settings = Settings()
    settings.navigation.active_page = "not_a_page"
    settings.console.height = 5

    problems = settings.validate()
    assert len(problems) == 2


def test_auto_model_routing_preference_round_trips():
    settings = Settings()
    settings.ui.auto_model_routing = True
    restored, problems = Settings.from_dict(settings.to_dict())
    assert problems == []
    assert restored.ui.auto_model_routing is True


def test_auto_model_routing_defaults_off_for_older_settings():
    restored, problems = Settings.from_dict({"schema_version": SCHEMA_VERSION, "ui": {}})
    assert restored.ui.auto_model_routing is False
