"""Validation and persistence tests for the opt-in provider configuration."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from orion.agent.planner_model import ModelPlanner
from orion.automation.wiring import automation_config_from_providers
from orion.config.providers import (
    SCHEMA_VERSION,
    AutomationProviderConfig,
    FilesystemProviderConfig,
    ProviderConfigStoreError,
    ProviderConfiguration,
    ProviderConfigurationStore,
    ProviderConfigValidationError,
    ProviderDescriptor,
    ProviderMode,
    WebProviderConfig,
)
from orion.core.services import build_default_services
from orion.models.host_openai_compatible import OpenAICompatibleLocalModelHost


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "workspace"
    root.mkdir(exist_ok=True)
    executable = root / "agent.exe"
    executable.write_text("not a real executable", encoding="utf-8")
    return root, executable


def _configured(tmp_path: Path) -> ProviderConfiguration:
    root, executable = _workspace(tmp_path)
    return ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        model_host=ProviderDescriptor(label="local host", backend="fake-backend"),
        voice_stt=ProviderDescriptor(label="local STT", backend="fake-stt"),
        voice_tts=ProviderDescriptor(label="local TTS", backend="fake-tts"),
        delegation=ProviderDescriptor(label="main agent", backend="fake-transport"),
        gaming=ProviderDescriptor(label="selected window", backend="fake-os-adapter"),
        automation=AutomationProviderConfig(
            approved_roots=(str(root),),
            allowed_executables=(str(executable),),
        ),
    )


def test_default_is_mock_and_default_deny() -> None:
    config = ProviderConfiguration()
    assert config.provider_mode is ProviderMode.MOCK
    assert config.schema_version == SCHEMA_VERSION
    assert config.validate() == []
    assert not config.model_host.is_configured()
    assert not config.voice_stt.is_configured()
    assert not config.voice_tts.is_configured()
    assert not config.delegation.is_configured()
    assert not config.gaming.is_configured()
    assert not config.automation.is_configured()
    raw = config.to_dict()
    assert set(raw) == {
        "schema_version",
        "provider_mode",
        "model_host",
        "voice_stt",
        "voice_tts",
        "delegation",
        "gaming",
        "automation",
        "filesystem",
        "web",
        "llama_cpp",
    }
    assert raw["provider_mode"] == "mock"
    assert raw["automation"] == {"approved_roots": [], "allowed_executables": []}
    assert raw["filesystem"] == {"allowed_roots": []}


def test_filesystem_roots_are_explicit_existing_directories(tmp_path: Path) -> None:
    root, _ = _workspace(tmp_path)
    allowed = ProviderConfiguration(filesystem=FilesystemProviderConfig((str(root),)))
    assert allowed.validate() == []
    missing = ProviderConfiguration(
        filesystem=FilesystemProviderConfig((str(tmp_path / "missing"),))
    )
    assert any("does not exist" in problem for problem in missing.validate())
    relative = ProviderConfiguration(filesystem=FilesystemProviderConfig(("workspace",)))
    assert any("absolute" in problem for problem in relative.validate())


def test_unknown_mode_is_rejected() -> None:
    raw = ProviderConfiguration().to_dict()
    raw["provider_mode"] = "external-automatically"
    with pytest.raises(ProviderConfigValidationError, match="provider_mode"):
        ProviderConfiguration.from_dict(raw)


def test_invalid_roots_are_rejected(tmp_path: Path) -> None:
    root, executable = _workspace(tmp_path)
    relative = ProviderConfiguration(
        automation=AutomationProviderConfig(approved_roots=("workspace",))
    )
    assert any("absolute" in problem for problem in relative.validate())

    missing = ProviderConfiguration(
        automation=AutomationProviderConfig(approved_roots=(str(tmp_path / "absent"),))
    )
    assert any("does not exist" in problem for problem in missing.validate())

    file_as_root = ProviderConfiguration(
        automation=AutomationProviderConfig(approved_roots=(str(executable),))
    )
    assert any("not a directory" in problem for problem in file_as_root.validate())

    traversal = ProviderConfiguration(
        automation=AutomationProviderConfig(approved_roots=(str(root / ".."),))
    )
    assert any("'..'" in problem for problem in traversal.validate())


def test_shells_relative_paths_and_outside_executables_are_rejected(tmp_path: Path) -> None:
    root, executable = _workspace(tmp_path)
    outside = tmp_path / "outside.exe"
    outside.write_text("not a real executable", encoding="utf-8")
    shell = root / "powershell.exe"
    shell.write_text("not a real executable", encoding="utf-8")

    def problems_for(executable_path: str) -> list[str]:
        config = ProviderConfiguration(
            automation=AutomationProviderConfig(
                approved_roots=(str(root),),
                allowed_executables=(executable_path,),
            )
        )
        return config.validate()

    assert any("shell" in problem for problem in problems_for(str(shell)))
    assert any("absolute" in problem for problem in problems_for("agent.exe"))
    assert any("outside approved roots" in problem for problem in problems_for(str(outside)))
    assert any("does not exist" in problem for problem in problems_for(str(root / "gone.exe")))
    assert problems_for(str(executable)) == []


def test_unknown_fields_are_rejected_instead_of_ignored() -> None:
    raw = ProviderConfiguration().to_dict()
    raw["api_token"] = "must-not-be-accepted"
    with pytest.raises(ProviderConfigValidationError, match="unknown field"):
        ProviderConfiguration.from_dict(raw)
    raw.pop("api_token")
    raw["voice_stt"]["transport"] = "callable"
    with pytest.raises(ProviderConfigValidationError, match="unknown field"):
        ProviderConfiguration.from_dict(raw)


def test_newer_schema_is_refused() -> None:
    raw = ProviderConfiguration().to_dict()
    raw["schema_version"] = SCHEMA_VERSION + 1
    with pytest.raises(ProviderConfigValidationError, match="newer than this build"):
        ProviderConfiguration.from_dict(raw)


def test_json_round_trip_is_atomic_and_primitive_only(tmp_path: Path) -> None:
    configured = _configured(tmp_path)
    store = ProviderConfigurationStore(tmp_path / "providers.json")
    assert store.load() == ProviderConfiguration()  # absent file: default-deny

    store.save(configured)
    assert json.loads(store.path.read_text(encoding="utf-8")) == configured.to_dict()
    assert not store.path.with_name(store.path.name + ".tmp").exists()
    assert store.load() == configured
    assert json.dumps(configured.to_dict())  # no callables or exotic objects


def test_local_model_provider_configuration_and_v1_upgrade() -> None:
    raw = ProviderConfiguration().to_dict()
    raw["schema_version"] = 1
    legacy = ProviderConfiguration.from_dict(raw)
    assert legacy.schema_version == SCHEMA_VERSION
    assert legacy.model_host.endpoint == ""
    raw["schema_version"] = 2
    previous = ProviderConfiguration.from_dict(raw)
    assert previous.schema_version == SCHEMA_VERSION
    assert previous.filesystem.allowed_roots == ()

    local = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        model_host=ProviderDescriptor(
            label="Ollama",
            backend="ollama",
            model="qwen-local",
            endpoint="http://127.0.0.1:11434/v1",
            api_key_env="OLLAMA_API_KEY",
        ),
    )
    assert local.validate() == []
    unsafe = replace(
        local,
        model_host=replace(local.model_host, endpoint="http://models.example/v1"),
    )
    assert any("loopback" in issue for issue in unsafe.validate())


def test_external_ollama_configuration_composes_shared_real_host(tmp_path: Path) -> None:
    config = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        model_host=ProviderDescriptor(
            label="Ollama",
            backend="ollama",
            model="qwen2.5-coder:3b",
            endpoint="http://127.0.0.1:11434/v1",
        ),
    )

    services = build_default_services(
        db_path=tmp_path / "orion.db",
        provider_config=config,
    )

    host = services.model_manager.host
    assert isinstance(host, OpenAICompatibleLocalModelHost)
    assert host.is_mock is False
    assert isinstance(services.agent.planner, ModelPlanner)
    assert services.agent.planner.is_mock is False
    assert services.agent.planner._host is host
    assert services.configured_model_profile is not None
    assert services.configured_model_profile.base_model.identity == "qwen2.5-coder:3b"
    assert services.configured_model_profile.base_model.backend == "ollama"
    assert services.configured_model_profile.compatibility["endpoint"] == (
        "http://127.0.0.1:11434/v1"
    )


def test_external_llama_cpp_configuration_composes_shared_real_host(tmp_path: Path) -> None:
    config = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        model_host=ProviderDescriptor(
            label="llama.cpp",
            backend="llama_cpp",
            model="qwen2.5-coder-3b",
            endpoint="http://127.0.0.1:8091/v1",
        ),
    )

    services = build_default_services(
        db_path=tmp_path / "orion.db",
        provider_config=config,
    )

    host = services.model_manager.host
    assert isinstance(host, OpenAICompatibleLocalModelHost)
    assert host.is_mock is False
    assert host.backend == "llama_cpp"
    assert isinstance(services.agent.planner, ModelPlanner)
    assert services.configured_model_profile is not None
    assert services.configured_model_profile.base_model.backend == "llama_cpp"
    assert services.configured_model_profile.compatibility["endpoint"] == (
        "http://127.0.0.1:8091/v1"
    )


def test_local_model_descriptor_does_not_override_mock_mode(tmp_path: Path) -> None:
    config = ProviderConfiguration(
        provider_mode=ProviderMode.MOCK,
        model_host=ProviderDescriptor(
            label="Ollama",
            backend="ollama",
            model="qwen2.5-coder:3b",
            endpoint="http://127.0.0.1:11434/v1",
        ),
    )

    services = build_default_services(
        db_path=tmp_path / "orion.db",
        provider_config=config,
    )

    assert services.model_manager.is_mock is False
    assert getattr(services.agent.planner, "is_mock", False) is False
    assert services.configured_model_profile is None


def test_no_secret_or_callable_can_be_persisted(tmp_path: Path) -> None:
    def transport(_request: object) -> dict[str, object]:
        return {}

    raw = ProviderConfiguration().to_dict()
    raw["delegation"] = {"backend": transport}
    with pytest.raises(ProviderConfigValidationError, match="expected text"):
        ProviderConfiguration.from_dict(raw)

    invalid = replace(
        ProviderConfiguration(),
        model_host=ProviderDescriptor(label="host", path=transport),  # type: ignore[arg-type]
    )
    store = ProviderConfigurationStore(tmp_path / "providers.json")
    with pytest.raises(ProviderConfigValidationError):
        store.save(invalid)
    assert not store.path.exists()


def test_corrupt_document_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "providers.json"
    path.write_text("{not json", encoding="utf-8")
    store = ProviderConfigurationStore(path)
    with pytest.raises(ProviderConfigStoreError, match="not valid JSON"):
        store.load()


def test_automation_factory_uses_provider_scope_and_default_deny(tmp_path: Path) -> None:
    from orion.permissions import PermissionGateway

    gateway = PermissionGateway()
    config = automation_config_from_providers(_configured(tmp_path), permission_gateway=gateway)
    root, executable = _workspace(tmp_path)
    assert config.approved_roots == [str(root.resolve())]
    assert config.allowed_executables == {str(executable.resolve())}
    assert config.permission_gateway is gateway
    assert config.validate() == []

    with pytest.raises(ValueError, match="default deny"):
        automation_config_from_providers(ProviderConfiguration(), permission_gateway=gateway)

    invalid = replace(
        _configured(tmp_path),
        automation=AutomationProviderConfig(
            approved_roots=(str(root),),
            allowed_executables=(str(sys.executable),),  # outside approved roots
        ),
    )
    with pytest.raises(ValueError, match="invalid provider configuration"):
        automation_config_from_providers(invalid, permission_gateway=gateway)


def test_web_domain_policy_round_trips_and_matches_subdomains() -> None:
    config = ProviderConfiguration(
        web=WebProviderConfig(
            allowed_domains=("example.com",),
            denied_domains=("evil.example.com",),
        )
    )
    assert config.validate() == []
    restored = ProviderConfiguration.from_dict(config.to_dict())
    assert restored.web == config.web

    policy = config.web
    assert policy.permits("example.com") is True
    assert policy.permits("docs.example.com") is True
    assert policy.permits("evil.example.com") is False
    assert policy.permits("example.org") is False


def test_web_domain_policy_rejects_non_domain_entries() -> None:
    raw = {
        "schema_version": SCHEMA_VERSION,
        "web": {"allowed_domains": ["https://example.com/path"]},
    }
    with pytest.raises(ProviderConfigValidationError, match="bare lowercase domain"):
        ProviderConfiguration.from_dict(raw)
