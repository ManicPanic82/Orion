"""Local Ollama, LM Studio and llama.cpp adapters using OpenAI-compatible chat.

The adapter uses the standard library only. It talks to a configured local
HTTP endpoint and never downloads or loads model weights itself.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import threading
from collections.abc import Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from orion.models.errors import ModelLoadError, UnsupportedBackendError
from orion.models.host import BaseHostAdapter, RuntimeDescription
from orion.models.profile import AdapterRequirement, ModelProfile
from orion.models.state import ModelLoadState

# A local model may need minutes to cold-load into VRAM before the first
# token. The socket timeout bounds silence between bytes, not total runtime,
# so a generous default does not let an actively streaming request hang.
_DEFAULT_REQUEST_TIMEOUT_S = 600.0

_DEFAULT_ENDPOINTS = {
    "ollama": "http://127.0.0.1:11434/v1",
    "lm_studio": "http://127.0.0.1:1234/v1",
    # llama-server's default port; see docs/operations/GTX980 notes for the
    # validated 980 deployment on a custom port.
    "llama_cpp": "http://127.0.0.1:8080/v1",
}


class LocalEndpointError(ModelLoadError):
    """A local compatible endpoint could not serve a request."""


class OpenAICompatibleLocalModelHost(BaseHostAdapter):
    """Real local model host for Ollama, LM Studio, llama.cpp and compatible servers."""

    def __init__(
        self,
        backend: str,
        *,
        endpoint: str | None = None,
        api_key_env: str = "",
        timeout_s: float = _DEFAULT_REQUEST_TIMEOUT_S,
    ) -> None:
        super().__init__()
        if backend not in _DEFAULT_ENDPOINTS:
            raise UnsupportedBackendError(f"unsupported local model backend: {backend}")
        self.backend = backend
        self.endpoint = self._validate_endpoint(endpoint or _DEFAULT_ENDPOINTS[backend])
        self._api_key_env = api_key_env
        self._timeout_s = timeout_s
        self._active_event: threading.Event | None = None
        self._active_lock = threading.Lock()
        self._last_error: str | None = None
        self._description = RuntimeDescription(
            backend=backend,
            available=True,
            supports_adapters=False,
            supports_quantisation=["none"],
            device="local-server",
            mock=False,
            details={"endpoint": self.endpoint, "connection": "not checked"},
        )

    def describe_runtime(self) -> RuntimeDescription:
        return self._description

    def supports_backend(self, backend: str) -> bool:
        return backend == self.backend

    def load(self, profile: ModelProfile) -> None:
        if not self.supports_backend(profile.base_model.backend):
            raise UnsupportedBackendError(
                f"profile backend {profile.base_model.backend!r} does not match {self.backend!r}"
            )
        if profile.adapter.requirement is AdapterRequirement.REQUIRED:
            raise ModelLoadError("local OpenAI-compatible endpoints do not support Orion adapters")
        model = profile.base_model.identity.strip()
        if not model:
            raise ModelLoadError("profile must name a model loaded by the local endpoint")
        configured_endpoint = profile.compatibility.get("endpoint", self.endpoint)
        self.endpoint = self._validate_endpoint(str(configured_endpoint))
        self._state = ModelLoadState.LOADING
        try:
            available = self._available_models()
            if model not in available:
                raise ModelLoadError(
                    f"model {model!r} is not reported by the local endpoint; "
                    "load it in Ollama or LM Studio and check the profile model identifier"
                )
        except Exception as exc:
            self._state = ModelLoadState.FAILED
            self._profile = None
            self._last_error = str(exc)
            raise ModelLoadError(f"could not connect to the local model endpoint: {exc}") from exc
        self._profile = profile
        self._state = ModelLoadState.READY
        self._last_error = None
        self._description.details["connection"] = "connected"

    def unload(self) -> None:
        with self._active_lock:
            if self._active_event is not None:
                self._active_event.set()
        self._profile = None
        self._state = ModelLoadState.UNLOADED
        self._description.details["connection"] = "not connected"

    def cancel_generation(self) -> None:
        super().cancel_generation()
        with self._active_lock:
            if self._active_event is not None:
                self._active_event.set()

    def generate(
        self,
        prompt: str,
        *,
        max_tokens: int | None = None,
        max_new_tokens: int | None = None,
        cancel_event: threading.Event | None = None,
        **_kwargs: object,
    ) -> str:
        if self._profile is None or self._state is not ModelLoadState.READY:
            raise ModelLoadError("no local model is connected")
        result: list[str] = []
        self.stream_chat(
            [{"role": "user", "content": prompt}],
            on_delta=result.append,
            max_tokens=max_tokens if max_tokens is not None else max_new_tokens,
            cancel_event=cancel_event,
        )
        return "".join(result)

    def stream_chat(
        self,
        messages: Sequence[dict[str, str]],
        *,
        on_delta: Callable[[str], None],
        max_tokens: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        profile = self._profile
        if profile is None or self._state is not ModelLoadState.READY:
            raise ModelLoadError("no local model is connected")
        event = cancel_event or threading.Event()
        with self._active_lock:
            self._active_event = event
        try:
            payload = {
                "model": profile.base_model.identity,
                "messages": list(messages),
                "stream": True,
                "max_tokens": max_tokens or profile.generation_limit,
            }
            request = self._request("POST", f"{self.endpoint}/chat/completions", payload)
            with urlopen(request, timeout=self._timeout_s) as response:
                while not event.is_set():
                    try:
                        line = response.readline()
                    except (TimeoutError, OSError):
                        if event.is_set():
                            break
                        continue
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == b"[DONE]":
                        if data == b"[DONE]":
                            break
                        continue
                    try:
                        event_payload = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise LocalEndpointError(
                            "local endpoint sent malformed stream data"
                        ) from exc
                    choices = event_payload.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    delta = choices[0].get("delta", {})
                    content = delta.get("content") if isinstance(delta, dict) else None
                    if isinstance(content, str) and content:
                        on_delta(content)
            if event.is_set():
                return
        except HTTPError as exc:
            # Surface the server's own message (for example Ollama's
            # "timed out waiting for llama-server to start"), not just a code.
            body = ""
            with contextlib.suppress(Exception):
                body = exc.read().decode("utf-8", "replace").strip()[:300]
            detail = f"HTTP {exc.code}" + (f": {body}" if body else "")
            self._last_error = detail
            self._description.details["connection"] = "error"
            raise LocalEndpointError(f"local model request failed: {detail}") from exc
        except (URLError, OSError, ValueError) as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            self._description.details["connection"] = "error"
            raise LocalEndpointError(
                f"local model request failed: {type(exc).__name__}: {exc}"
            ) from exc
        finally:
            with self._active_lock:
                if self._active_event is event:
                    self._active_event = None

    def health_check(self):  # noqa: ANN201 - HealthCheck imported without model package cycle
        from orion.core.health import HealthCheck, HealthStatus

        if self._profile is None or self._state is not ModelLoadState.READY:
            return HealthCheck(name="model", status=HealthStatus.FAILED, detail="no model loaded")
        try:
            models = self._available_models()
        except Exception as exc:
            self._description.details["connection"] = "error"
            return HealthCheck(
                name="model",
                status=HealthStatus.FAILED,
                detail=f"local endpoint check failed ({type(exc).__name__})",
            )
        if self._profile.base_model.identity not in models:
            return HealthCheck(
                name="model",
                status=HealthStatus.FAILED,
                detail="configured model is no longer available at the endpoint",
            )
        self._description.details["connection"] = "connected"
        self._last_error = None
        return HealthCheck(
            name="model", status=HealthStatus.OK, detail="local model endpoint ready"
        )

    def _available_models(self) -> set[str]:
        request = self._request("GET", f"{self.endpoint}/models")
        with urlopen(request, timeout=min(self._timeout_s, 120.0)) as response:
            payload = json.loads(response.read().decode("utf-8"))
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise LocalEndpointError("local endpoint returned an invalid model list")
        return {
            item["id"]
            for item in models
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }

    def _request(self, method: str, url: str, payload: dict[str, object] | None = None) -> Request:
        headers = {
            "Accept": "text/event-stream, application/json",
            "Content-Type": "application/json",
        }
        key = os.environ.get(self._api_key_env, "") if self._api_key_env else ""
        if key:
            headers["Authorization"] = f"Bearer {key}"
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return Request(url, data=data, headers=headers, method=method)

    @staticmethod
    def _validate_endpoint(endpoint: str) -> str:
        parts = urlsplit(endpoint.strip().rstrip("/"))
        if (
            parts.scheme != "http"
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "local model endpoint must be an HTTP loopback URL without credentials"
            )
        hostname = parts.hostname.lower()
        if hostname not in {"localhost"}:
            try:
                if not ipaddress.ip_address(hostname).is_loopback:
                    raise ValueError("model endpoint must use a loopback address")
            except ValueError as exc:
                if "does not appear" in str(exc):
                    raise ValueError("model endpoint must use a loopback address") from exc
                raise
        if parts.path not in {"", "/v1"}:
            raise ValueError("model endpoint base path must be empty or /v1")
        path = parts.path.rstrip("/")
        if path != "/v1":
            path = "/v1"
        return f"http://{parts.netloc}{path}"
