"""Versioned, validated, opt-in configuration for real provider boundaries.

This document describes *which* external facilities the user has selected. It
is deliberately not a runtime registry:

* It stores non-secret descriptors, including approved HTTP loopback model
  endpoints. **No tokens, credentials, endpoints with embedded secrets,
  callables, transports or adapters are stored or inferred from it.**
* Real providers are injected programmatically via
  :func:`orion.core.services.build_default_services`, except the built-in
  Ollama/LM Studio/llama.cpp local model adapters. Selecting ``EXTERNAL``
  without the corresponding injection does **not** create a substitute or a
  silent fallback: composition raises a typed
  :class:`ProviderConfigurationError`, and individual adapters raise explicit
  ``UNAVAILABLE`` typed errors when their callables are absent. A mock is never
  presented as a real connected provider.
* ``MOCK`` is the default. No roots, no executable allowlist, and no external
  capability are enabled by default. Automation stays default-deny until an
  administrator supplies explicit approved roots and an executable allowlist,
  which still pass through the Permission Gateway at execution time.

The persistence rules mirror :mod:`orion.config.store`: writes are atomic
(temporary file in the same directory followed by ``os.replace``), a document
from a newer build is refused, and malformed documents raise typed errors
rather than being reinterpreted as a permissive configuration. Callables are
rejected at save time; a JSON document cannot express them.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from orion.automation.wiring import _SHELL_EXECUTABLES
from orion.config.paths import app_data_dir

__all__ = [
    "SCHEMA_VERSION",
    "AutomationProviderConfig",
    "LlamaServerProviderConfig",
    "ProviderConfiguration",
    "ProviderConfigurationError",
    "ProviderConfigStoreError",
    "ProviderConfigValidationError",
    "ProviderConfigurationStore",
    "ProviderDescriptor",
    "ProviderMode",
    "WebProviderConfig",
]

SCHEMA_VERSION = 4

_MAX_TEXT_LENGTH = 512
_MAX_ENTRIES = 256
_MAX_LLAMA_CONTEXT = 1_048_576
_MAX_LLAMA_ARGS = 64
_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$")


def _domain_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


_DESCRIPTOR_KEYS = ("label", "backend", "path", "endpoint", "model", "api_key_env")
_PROVIDER_KEYS = ("model_host", "voice_stt", "voice_tts", "delegation", "gaming")
_TOP_LEVEL_KEYS = (
    "schema_version",
    "provider_mode",
    *_PROVIDER_KEYS,
    "automation",
    "filesystem",
    "web",
    "llama_cpp",
)


class ProviderConfigurationError(ValueError):
    """Base typed error for an unusable provider configuration."""


class ProviderConfigValidationError(ProviderConfigurationError):
    """The configuration document is invalid or would widen policy silently."""


class ProviderConfigStoreError(ProviderConfigurationError):
    """The configuration document could not be read or written safely."""


class ProviderMode(StrEnum):
    """Whether the resident pipeline may use injected real providers."""

    MOCK = "mock"
    EXTERNAL = "external"


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    """Non-secret description of one provider the user has selected.

    ``label`` and ``backend`` are bounded human-facing identifiers. ``path``,
    when set, must be absolute; it is never resolved to a callable by this
    module. None of these fields may carry credentials: they are written to a
    plaintext JSON document.
    """

    label: str = ""
    backend: str = ""
    path: str = ""
    endpoint: str = ""
    model: str = ""
    api_key_env: str = ""

    def is_configured(self) -> bool:
        """True when the user has selected a provider for this capability."""
        return bool(self.label or self.backend or self.path or self.endpoint or self.model)

    def validate(self, prefix: str, problems: list[str]) -> None:
        for key in _DESCRIPTOR_KEYS:
            _validate_text(getattr(self, key), f"{prefix}.{key}", problems)
        if self.path:
            _validate_absolute_path(self.path, f"{prefix}.path", problems)
        if self.endpoint:
            _validate_loopback_endpoint(self.endpoint, f"{prefix}.endpoint", problems)
        if self.api_key_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", self.api_key_env):
            problems.append(f"{prefix}.api_key_env: expected an environment variable name")
        if self.backend in {"ollama", "lm_studio", "llama_cpp"} and not self.model:
            problems.append(f"{prefix}.model: a model identifier is required for {self.backend}")

    def to_dict(self) -> dict[str, str]:
        return {
            "label": self.label,
            "backend": self.backend,
            "path": self.path,
            "endpoint": self.endpoint,
            "model": self.model,
            "api_key_env": self.api_key_env,
        }

    @classmethod
    def from_dict(
        cls, raw: Mapping[str, Any], prefix: str, problems: list[str]
    ) -> ProviderDescriptor:
        section = _section(raw, prefix, problems)
        _reject_unknown_keys(section, _DESCRIPTOR_KEYS, prefix, problems)
        return cls(
            label=_text(section, "label", "", f"{prefix}.label", problems),
            backend=_text(section, "backend", "", f"{prefix}.backend", problems),
            path=_text(section, "path", "", f"{prefix}.path", problems),
            endpoint=_text(section, "endpoint", "", f"{prefix}.endpoint", problems),
            model=_text(section, "model", "", f"{prefix}.model", problems),
            api_key_env=_text(section, "api_key_env", "", f"{prefix}.api_key_env", problems),
        )


@dataclass(frozen=True, slots=True)
class AutomationProviderConfig:
    """Explicit, user-configured automation scope. Empty means default-deny.

    Roots must be existing absolute directories. Executables must be existing
    absolute files inside an approved root, and unrestricted shells are never
    accepted. These checks precede the existing
    :class:`orion.automation.wiring.AutomationConfig` validation; they do not
    replace the Permission Gateway, which still decides every side effect.
    """

    approved_roots: tuple[str, ...] = ()
    allowed_executables: tuple[str, ...] = ()

    def is_configured(self) -> bool:
        return bool(self.approved_roots or self.allowed_executables)

    def validate(self, prefix: str, problems: list[str]) -> None:
        _validate_entries(self.approved_roots, f"{prefix}.approved_roots", problems)
        _validate_entries(self.allowed_executables, f"{prefix}.allowed_executables", problems)

        roots: list[Path] = []
        for value in self.approved_roots:
            resolved = _existing_directory(value, f"{prefix}.approved_roots", problems)
            if resolved is not None and not _contains(resolved, roots):
                roots.append(resolved)

        for value in self.allowed_executables:
            _validate_executable(value, roots, f"{prefix}.allowed_executables", problems)

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "approved_roots": list(self.approved_roots),
            "allowed_executables": list(self.allowed_executables),
        }

    @classmethod
    def from_dict(
        cls, raw: Mapping[str, Any], prefix: str, problems: list[str]
    ) -> AutomationProviderConfig:
        section = _section(raw, prefix, problems)
        keys = ("approved_roots", "allowed_executables")
        _reject_unknown_keys(section, keys, prefix, problems)
        return cls(
            approved_roots=_strings(
                section, "approved_roots", f"{prefix}.approved_roots", problems
            ),
            allowed_executables=_strings(
                section, "allowed_executables", f"{prefix}.allowed_executables", problems
            ),
        )


@dataclass(frozen=True, slots=True)
class LlamaServerProviderConfig:
    """Explicit, non-secret configuration for a llama.cpp server Orion manages.

    When this section is configured with ``model_host.backend = "llama_cpp"``,
    Core starts the executable on startup and stops it on shutdown. The
    executable and model must be absolute existing files; the process is
    launched with an argument list (never a shell) and is not model
    controllable.
    """

    executable: str = ""
    model_path: str = ""
    port: int = 8080
    device: str = ""
    context: int = 8192
    startup_timeout_s: float = 300.0
    extra_args: tuple[str, ...] = ()
    log_path: str = ""
    auto_restart: bool = True

    def is_configured(self) -> bool:
        return bool(self.executable or self.model_path)

    def validate(self, prefix: str, problems: list[str]) -> None:
        if bool(self.executable) != bool(self.model_path):
            problems.append(f"{prefix}: executable and model_path must be set together")
        if self.executable:
            path = _validate_absolute_path(self.executable, f"{prefix}.executable", problems)
            if path is not None and not path.is_file():
                problems.append(f"{prefix}.executable: file does not exist: {self.executable!r}")
        if self.model_path:
            path = _validate_absolute_path(self.model_path, f"{prefix}.model_path", problems)
            if path is not None and not path.is_file():
                problems.append(f"{prefix}.model_path: file does not exist: {self.model_path!r}")
        if (
            isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
        ):
            problems.append(f"{prefix}.port: expected an integer between 1 and 65535")
        if (
            isinstance(self.context, bool)
            or not isinstance(self.context, int)
            or not (0 <= self.context <= _MAX_LLAMA_CONTEXT)
        ):
            problems.append(
                f"{prefix}.context: expected an integer between 0 and {_MAX_LLAMA_CONTEXT}"
            )
        if (
            isinstance(self.startup_timeout_s, bool)
            or not isinstance(self.startup_timeout_s, (int, float))
            or not 1 <= float(self.startup_timeout_s) <= 3600
        ):
            problems.append(f"{prefix}.startup_timeout_s: expected a number between 1 and 3600")
        _validate_text(self.device, f"{prefix}.device", problems)
        _validate_text(self.log_path, f"{prefix}.log_path", problems)
        if self.log_path:
            _validate_absolute_path(self.log_path, f"{prefix}.log_path", problems)
        if not isinstance(self.auto_restart, bool):
            problems.append(f"{prefix}.auto_restart: expected true or false")
        if not isinstance(self.extra_args, (list, tuple)) or isinstance(
            self.extra_args, (str, bytes)
        ):
            problems.append(f"{prefix}.extra_args: expected a list of argument strings")
            return
        if len(self.extra_args) > _MAX_LLAMA_ARGS:
            problems.append(f"{prefix}.extra_args: too many entries (max {_MAX_LLAMA_ARGS})")
        for index, value in enumerate(self.extra_args):
            _validate_text(value, f"{prefix}.extra_args[{index}]", problems)
            if isinstance(value, str) and not value.strip():
                problems.append(f"{prefix}.extra_args[{index}]: empty argument")

    def to_dict(self) -> dict[str, Any]:
        return {
            "executable": self.executable,
            "model_path": self.model_path,
            "port": int(self.port),
            "device": self.device,
            "context": int(self.context),
            "startup_timeout_s": float(self.startup_timeout_s),
            "extra_args": list(self.extra_args),
            "log_path": self.log_path,
            "auto_restart": bool(self.auto_restart),
        }

    @classmethod
    def from_dict(
        cls, raw: Mapping[str, Any], prefix: str, problems: list[str]
    ) -> LlamaServerProviderConfig:
        section = _section(raw, prefix, problems)
        keys = (
            "executable",
            "model_path",
            "port",
            "device",
            "context",
            "startup_timeout_s",
            "extra_args",
            "log_path",
            "auto_restart",
        )
        _reject_unknown_keys(section, keys, prefix, problems)
        port = section.get("port", 8080)
        if isinstance(port, bool) or not isinstance(port, int):
            problems.append(f"{prefix}.port: expected an integer, got {type(port).__name__}")
            port = 8080
        context = section.get("context", 8192)
        if isinstance(context, bool) or not isinstance(context, int):
            problems.append(f"{prefix}.context: expected an integer, got {type(context).__name__}")
            context = 8192
        timeout = section.get("startup_timeout_s", 300.0)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            problems.append(f"{prefix}.startup_timeout_s: expected a number")
            timeout = 300.0
        extra_args = section.get("extra_args", [])
        if not isinstance(extra_args, (list, tuple)) or isinstance(extra_args, (str, bytes)):
            problems.append(f"{prefix}.extra_args: expected a list of argument strings")
            extra_args = []
        return cls(
            executable=_text(section, "executable", "", f"{prefix}.executable", problems),
            model_path=_text(section, "model_path", "", f"{prefix}.model_path", problems),
            port=port,
            device=_text(section, "device", "", f"{prefix}.device", problems),
            context=context,
            startup_timeout_s=float(timeout),
            extra_args=tuple(str(item) for item in extra_args),
            log_path=_text(section, "log_path", "", f"{prefix}.log_path", problems),
            auto_restart=bool(section.get("auto_restart", True)),
        )


@dataclass(frozen=True, slots=True)
class FilesystemProviderConfig:
    """Explicit additional roots for read-only workspace capabilities.

    An empty list keeps access within the dedicated ``<data-dir>/workspace``
    selected by Core composition. Explicit roots must already exist.
    """

    allowed_roots: tuple[str, ...] = ()

    def validate(self, prefix: str, problems: list[str]) -> None:
        _validate_entries(self.allowed_roots, f"{prefix}.allowed_roots", problems)
        roots: list[Path] = []
        for value in self.allowed_roots:
            resolved = _existing_directory(value, f"{prefix}.allowed_roots", problems)
            if resolved is not None and resolved not in roots:
                roots.append(resolved)

    def to_dict(self) -> dict[str, list[str]]:
        return {"allowed_roots": list(self.allowed_roots)}

    @classmethod
    def from_dict(
        cls, raw: Mapping[str, Any], prefix: str, problems: list[str]
    ) -> FilesystemProviderConfig:
        section = _section(raw, prefix, problems)
        _reject_unknown_keys(section, ("allowed_roots",), prefix, problems)
        return cls(
            allowed_roots=_strings(section, "allowed_roots", f"{prefix}.allowed_roots", problems)
        )


@dataclass(frozen=True, slots=True)
class WebProviderConfig:
    """Optional domain policy for web research capabilities.

    Entries are bare lowercase domains and match the host or any subdomain.
    ``denied_domains`` always wins. A non-empty ``allowed_domains`` restricts
    page fetches and filters search results to those domains; empty lists leave
    the SSRF guard as the only restriction.
    """

    allowed_domains: tuple[str, ...] = ()
    denied_domains: tuple[str, ...] = ()

    def validate(self, prefix: str, problems: list[str]) -> None:
        for name, values in (
            ("allowed_domains", self.allowed_domains),
            ("denied_domains", self.denied_domains),
        ):
            _validate_entries(values, f"{prefix}.{name}", problems)
            for value in values:
                if not _DOMAIN_RE.match(value):
                    problems.append(f"{prefix}.{name}: {value!r} is not a bare lowercase domain")

    def permits(self, host: str) -> bool:
        normalized = str(host or "").strip().lower().rstrip(".")
        if any(_domain_matches(normalized, domain) for domain in self.denied_domains):
            return False
        if self.allowed_domains:
            return any(_domain_matches(normalized, domain) for domain in self.allowed_domains)
        return True

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "allowed_domains": list(self.allowed_domains),
            "denied_domains": list(self.denied_domains),
        }

    @classmethod
    def from_dict(
        cls, raw: Mapping[str, Any], prefix: str, problems: list[str]
    ) -> WebProviderConfig:
        section = _section(raw, prefix, problems)
        _reject_unknown_keys(section, ("allowed_domains", "denied_domains"), prefix, problems)
        return cls(
            allowed_domains=_plain_strings(
                section, "allowed_domains", f"{prefix}.allowed_domains", problems
            ),
            denied_domains=_plain_strings(
                section, "denied_domains", f"{prefix}.denied_domains", problems
            ),
        )


@dataclass(frozen=True, slots=True)
class ProviderConfiguration:
    """The complete versioned provider-selection document."""

    schema_version: int = SCHEMA_VERSION
    provider_mode: ProviderMode = ProviderMode.MOCK
    model_host: ProviderDescriptor = field(default_factory=ProviderDescriptor)
    voice_stt: ProviderDescriptor = field(default_factory=ProviderDescriptor)
    voice_tts: ProviderDescriptor = field(default_factory=ProviderDescriptor)
    delegation: ProviderDescriptor = field(default_factory=ProviderDescriptor)
    gaming: ProviderDescriptor = field(default_factory=ProviderDescriptor)
    automation: AutomationProviderConfig = field(default_factory=AutomationProviderConfig)
    filesystem: FilesystemProviderConfig = field(default_factory=FilesystemProviderConfig)
    web: WebProviderConfig = field(default_factory=WebProviderConfig)
    llama_cpp: LlamaServerProviderConfig = field(default_factory=LlamaServerProviderConfig)

    def validate(self) -> list[str]:
        """Return every invariant violation; an empty list means valid."""
        problems: list[str] = []
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != SCHEMA_VERSION
        ):
            problems.append(f"schema_version must be {SCHEMA_VERSION}, got {self.schema_version!r}")
        try:
            ProviderMode(self.provider_mode)
        except ValueError:
            allowed = ", ".join(member.value for member in ProviderMode)
            problems.append(f"provider_mode {self.provider_mode!r} is not one of [{allowed}]")
        for key in _PROVIDER_KEYS:
            descriptor = getattr(self, key)
            if not isinstance(descriptor, ProviderDescriptor):
                problems.append(f"{key}: expected a provider descriptor")
                continue
            descriptor.validate(key, problems)
        if not isinstance(self.automation, AutomationProviderConfig):
            problems.append("automation: expected an automation provider configuration")
        else:
            self.automation.validate("automation", problems)
        if not isinstance(self.filesystem, FilesystemProviderConfig):
            problems.append("filesystem: expected a filesystem provider configuration")
        else:
            self.filesystem.validate("filesystem", problems)
        if not isinstance(self.web, WebProviderConfig):
            problems.append("web: expected a web provider configuration")
        else:
            self.web.validate("web", problems)
        if not isinstance(self.llama_cpp, LlamaServerProviderConfig):
            problems.append("llama_cpp: expected a llama.cpp server configuration")
        else:
            self.llama_cpp.validate("llama_cpp", problems)
        return problems

    def to_dict(self) -> dict[str, Any]:
        """Return only JSON-safe, non-secret fields."""
        return {
            "schema_version": int(self.schema_version),
            "provider_mode": ProviderMode(self.provider_mode).value,
            **{key: getattr(self, key).to_dict() for key in _PROVIDER_KEYS},
            "automation": self.automation.to_dict(),
            "filesystem": self.filesystem.to_dict(),
            "web": self.web.to_dict(),
            "llama_cpp": self.llama_cpp.to_dict(),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ProviderConfiguration:
        """Parse a decoded document strictly, failing closed on any problem."""
        if not isinstance(raw, Mapping):
            raise ProviderConfigValidationError(
                f"provider configuration must be a JSON object, got {type(raw).__name__}"
            )
        problems: list[str] = []
        _reject_unknown_keys(raw, _TOP_LEVEL_KEYS, "document", problems)

        version = raw.get("schema_version", SCHEMA_VERSION)
        if isinstance(version, bool) or not isinstance(version, int):
            problems.append(f"schema_version: expected an integer, got {type(version).__name__}")
        elif version < 1 or version > SCHEMA_VERSION:
            if version > SCHEMA_VERSION:
                problems.append(
                    f"schema_version {version} is newer than this build "
                    f"(maximum supported: {SCHEMA_VERSION}); refusing to interpret it"
                )
            else:
                problems.append(f"schema_version {version} is invalid; minimum supported is 1")

        mode_value = raw.get("provider_mode", ProviderMode.MOCK.value)
        try:
            mode = ProviderMode(mode_value)
        except ValueError:
            mode = ProviderMode.MOCK
            allowed = ", ".join(member.value for member in ProviderMode)
            problems.append(f"provider_mode {mode_value!r} is not one of [{allowed}]")

        config = cls(
            # Version 1 is a compatible legacy form; its new local-model
            # descriptor values default empty and it is upgraded on next save.
            schema_version=SCHEMA_VERSION,
            provider_mode=mode,
            **{key: ProviderDescriptor.from_dict(raw, key, problems) for key in _PROVIDER_KEYS},
            automation=AutomationProviderConfig.from_dict(raw, "automation", problems),
            filesystem=FilesystemProviderConfig.from_dict(raw, "filesystem", problems),
            web=WebProviderConfig.from_dict(raw, "web", problems),
            llama_cpp=LlamaServerProviderConfig.from_dict(raw, "llama_cpp", problems),
        )
        problems.extend(config.validate())
        if problems:
            raise ProviderConfigValidationError(
                "invalid provider configuration: " + "; ".join(problems)
            )
        return config


class ProviderConfigurationStore:
    """Atomic reader/writer for the versioned provider configuration."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path if path is not None else app_data_dir() / "providers.json"

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> ProviderConfiguration:
        """Return the configured document, or the default-deny document if absent."""
        if not self._path.exists():
            return ProviderConfiguration()
        try:
            text = self._path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ProviderConfigStoreError(
                f"could not read provider configuration at {self._path}: {exc}"
            ) from exc
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProviderConfigStoreError(
                f"provider configuration is not valid JSON: {exc}"
            ) from exc
        return ProviderConfiguration.from_dict(raw)

    def save(self, config: ProviderConfiguration) -> None:
        """Validate ``config`` and persist it atomically."""
        problems = config.validate()
        if problems:
            raise ProviderConfigValidationError(
                "refusing to persist invalid provider configuration: " + "; ".join(problems)
            )
        payload = config.to_dict()
        _reject_non_json(payload, "document")
        text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"

        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self._path.with_name(self._path.name + ".tmp")
        with temp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, self._path)


# -- strict field helpers ---------------------------------------------------


def _section(raw: Mapping[str, Any], key: str, problems: list[str]) -> Mapping[str, Any]:
    value = raw.get(key, {})
    if not isinstance(value, Mapping):
        problems.append(f"{key}: expected an object, got {type(value).__name__}")
        return {}
    return value


def _reject_unknown_keys(
    section: Mapping[str, Any], allowed: Sequence[str], prefix: str, problems: list[str]
) -> None:
    for key in section:
        if key not in allowed:
            problems.append(f"{prefix}.{key}: unknown field (refusing to ignore configuration)")


def _validate_text(value: Any, field_name: str, problems: list[str]) -> None:
    if not isinstance(value, str):
        problems.append(f"{field_name}: expected text, got {type(value).__name__}")
        return
    if len(value) > _MAX_TEXT_LENGTH or any(ord(char) < 32 for char in value):
        problems.append(f"{field_name}: must be bounded printable text")


def _text(
    section: Mapping[str, Any], key: str, default: str, field_name: str, problems: list[str]
) -> str:
    if key not in section:
        return default
    value = section[key]
    _validate_text(value, field_name, problems)
    return value if isinstance(value, str) else default


def _validate_absolute_path(value: Any, field_name: str, problems: list[str]) -> Path | None:
    if not isinstance(value, str):
        problems.append(f"{field_name}: expected path text, got {type(value).__name__}")
        return None
    if len(value) > _MAX_TEXT_LENGTH:
        problems.append(f"{field_name}: path is too long")
        return None
    path = Path(value)
    if not path.is_absolute():
        problems.append(f"{field_name}: path must be absolute, got {value!r}")
        return None
    if ".." in path.parts:
        problems.append(f"{field_name}: path must not contain '..' segments")
        return None
    return path


def _validate_loopback_endpoint(value: str, field_name: str, problems: list[str]) -> None:
    """Local model endpoints may not silently send private prompts off-device."""
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        loopback = hostname == "localhost" or (
            hostname is not None and ipaddress.ip_address(hostname).is_loopback
        )
        valid = (
            parsed.scheme == "http"
            and loopback
            and parsed.username is None
            and parsed.password is None
            and parsed.query == ""
            and parsed.fragment == ""
            and parsed.path in {"", "/v1"}
        )
    except ValueError:
        valid = False
    if not valid:
        problems.append(
            f"{field_name}: expected an HTTP loopback endpoint without credentials, "
            "query, or custom path"
        )


def _validate_entries(values: Any, field_name: str, problems: list[str]) -> None:
    if not isinstance(values, (list, tuple)) or isinstance(values, (str, bytes)):
        problems.append(f"{field_name}: expected a list of absolute paths")
        return
    if len(values) > _MAX_ENTRIES:
        problems.append(f"{field_name}: too many entries (max {_MAX_ENTRIES})")


def _strings(
    section: Mapping[str, Any], key: str, field_name: str, problems: list[str]
) -> tuple[str, ...]:
    if key not in section:
        return ()
    values = section[key]
    _validate_entries(values, field_name, problems)
    if not isinstance(values, (list, tuple)) or isinstance(values, (str, bytes)):
        return ()
    result: list[str] = []
    for index, value in enumerate(values):
        item_name = f"{field_name}[{index}]"
        _validate_text(value, item_name, problems)
        if isinstance(value, str) and _validate_absolute_path(value, item_name, problems):
            result.append(value)
    return tuple(result)


def _plain_strings(
    section: Mapping[str, Any], key: str, field_name: str, problems: list[str]
) -> tuple[str, ...]:
    if key not in section:
        return ()
    values = section[key]
    _validate_entries(values, field_name, problems)
    if not isinstance(values, (list, tuple)) or isinstance(values, (str, bytes)):
        return ()
    result: list[str] = []
    for index, value in enumerate(values):
        item_name = f"{field_name}[{index}]"
        _validate_text(value, item_name, problems)
        if isinstance(value, str) and value.strip():
            result.append(value.strip().lower())
    return tuple(result)


def _existing_directory(value: str, field_name: str, problems: list[str]) -> Path | None:
    path = _validate_absolute_path(value, field_name, problems)
    if path is None:
        return None
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        problems.append(f"{field_name}: root does not exist: {value!r}")
        return None
    if not resolved.is_dir():
        problems.append(f"{field_name}: root is not a directory: {value!r}")
        return None
    return resolved


def _validate_executable(
    value: str, roots: Sequence[Path], field_name: str, problems: list[str]
) -> None:
    path = _validate_absolute_path(value, field_name, problems)
    if path is None:
        return
    # Reuse the service-layer shell policy; a shell alias cannot become an
    # allowlisted executable by giving it an absolute path.
    if Path(value).name.lower() in _SHELL_EXECUTABLES:
        problems.append(f"{field_name}: unrestricted shell executables are not allowed: {value!r}")
        return
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        problems.append(f"{field_name}: executable does not exist: {value!r}")
        return
    if not resolved.is_file():
        problems.append(f"{field_name}: executable is not a file: {value!r}")
        return
    if not any(resolved.is_relative_to(root) for root in roots):
        problems.append(f"{field_name}: executable is outside approved roots: {value!r}")


def _contains(candidate: Path, paths: Sequence[Path]) -> bool:
    key = os.path.normcase(str(candidate))
    return any(os.path.normcase(str(path)) == key for path in paths)


def _reject_non_json(value: Any, field_name: str) -> None:
    """Defense in depth: never persist a callable or an unexpected object."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            _reject_non_json(key, f"{field_name} key")
            _reject_non_json(item, f"{field_name}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _reject_non_json(item, f"{field_name}[{index}]")
        return
    raise ProviderConfigValidationError(
        f"{field_name}: provider configuration accepts only JSON values, "
        f"got {type(value).__name__} (callables must be injected at runtime)"
    )
