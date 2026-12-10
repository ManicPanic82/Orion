"""Configuration and composition for an Orion-managed llama.cpp server."""

from __future__ import annotations

from pathlib import Path

import pytest

from orion.config.providers import (
    SCHEMA_VERSION,
    LlamaServerProviderConfig,
    ProviderConfiguration,
    ProviderConfigurationError,
    ProviderConfigurationStore,
    ProviderDescriptor,
    ProviderMode,
)
from orion.core.services import build_default_services


def _stub_files(tmp_path: Path) -> tuple[Path, Path]:
    executable = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    executable.write_bytes(b"stub")
    model.write_bytes(b"stub")
    return executable, model


def test_llama_cpp_section_round_trips(tmp_path: Path) -> None:
    executable, model = _stub_files(tmp_path)
    config = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        llama_cpp=LlamaServerProviderConfig(
            executable=str(executable),
            model_path=str(model),
            port=8093,
            device="CUDA1",
            context=4096,
            extra_args=("--jinja",),
        ),
    )
    assert config.validate() == []

    store = ProviderConfigurationStore(tmp_path / "providers.json")
    store.save(config)
    loaded = store.load()

    assert loaded.llama_cpp == config.llama_cpp
    assert loaded.schema_version == SCHEMA_VERSION


def test_llama_cpp_section_requires_existing_paths(tmp_path: Path) -> None:
    config = ProviderConfiguration(
        llama_cpp=LlamaServerProviderConfig(executable=str(tmp_path / "missing.exe"))
    )
    problems = config.validate()
    assert any("set together" in problem for problem in problems)
    assert any("does not exist" in problem for problem in problems)


def test_managed_llama_cpp_server_derives_the_host_endpoint(tmp_path: Path) -> None:
    executable, model = _stub_files(tmp_path)
    config = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        model_host=ProviderDescriptor(label="llama.cpp", backend="llama_cpp", model="qwen"),
        llama_cpp=LlamaServerProviderConfig(
            executable=str(executable), model_path=str(model), port=8093
        ),
    )

    services = build_default_services(db_path=tmp_path / "orion.db", provider_config=config)

    assert services.llama_server is not None
    assert services.llama_server.endpoint == "http://127.0.0.1:8093/v1"
    assert services.model_manager.host.endpoint == "http://127.0.0.1:8093/v1"
    assert services.configured_model_profile is not None
    assert services.configured_model_profile.compatibility["endpoint"] == (
        "http://127.0.0.1:8093/v1"
    )


def test_managed_llama_cpp_server_rejects_a_mismatched_endpoint(tmp_path: Path) -> None:
    executable, model = _stub_files(tmp_path)
    config = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        model_host=ProviderDescriptor(
            label="llama.cpp",
            backend="llama_cpp",
            model="qwen",
            endpoint="http://127.0.0.1:9999/v1",
        ),
        llama_cpp=LlamaServerProviderConfig(
            executable=str(executable), model_path=str(model), port=8093
        ),
    )

    with pytest.raises(ProviderConfigurationError, match="does not match"):
        build_default_services(db_path=tmp_path / "orion.db", provider_config=config)


def test_managed_llama_cpp_server_requires_the_llama_cpp_backend(tmp_path: Path) -> None:
    executable, model = _stub_files(tmp_path)
    config = ProviderConfiguration(
        provider_mode=ProviderMode.EXTERNAL,
        model_host=ProviderDescriptor(
            label="Ollama",
            backend="ollama",
            model="qwen",
            endpoint="http://127.0.0.1:11434/v1",
        ),
        llama_cpp=LlamaServerProviderConfig(
            executable=str(executable), model_path=str(model), port=8093
        ),
    )

    with pytest.raises(ProviderConfigurationError, match="llama_cpp server is configured"):
        build_default_services(db_path=tmp_path / "orion.db", provider_config=config)
