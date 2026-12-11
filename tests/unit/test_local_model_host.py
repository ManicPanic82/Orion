from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from orion.models.host_openai_compatible import OpenAICompatibleLocalModelHost
from orion.models.profile import BaseModelRef, ModelProfile


class Endpoint:
    def __init__(
        self,
        *,
        fail_status: int | None = None,
        fail_body: str = "",
        stream_lines: list[bytes] | None = None,
        models: list[str] | None = None,
    ) -> None:
        self.fail_status = fail_status
        self.fail_body = fail_body
        self.stream_lines = stream_lines
        self.models = ["tiny"] if models is None else models

    def __enter__(self):
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                body = json.dumps({"data": [{"id": model} for model in endpoint.models]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if endpoint.fail_status is not None:
                    body = endpoint.fail_body.encode()
                    self.send_response(endpoint.fail_status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                lines = endpoint.stream_lines
                if lines is None:
                    lines = [
                        b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n',
                        b"data: [DONE]\n\n",
                    ]
                for line in lines:
                    self.wfile.write(line)
                self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        return self

    def __exit__(self, *_args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def test_local_openai_compatible_host_loads_and_streams():
    with Endpoint() as endpoint:
        host = OpenAICompatibleLocalModelHost("ollama", endpoint=endpoint.url)
        profile = ModelProfile(
            profile_id="local-tiny",
            base_model=BaseModelRef(identity="tiny", backend="ollama"),
            compatibility={"endpoint": endpoint.url},
        )
        host.load(profile)
        chunks: list[str] = []
        host.stream_chat([{"role": "user", "content": "hi"}], on_delta=chunks.append)
        assert "".join(chunks) == "hello"
        assert host.health_check().status.value == "ok"


def test_local_model_host_refuses_non_loopback_endpoint():
    import pytest

    with pytest.raises(ValueError, match="loopback"):
        OpenAICompatibleLocalModelHost("ollama", endpoint="http://example.com:11434/v1")


def test_default_timeout_allows_a_slow_local_cold_start() -> None:
    from orion.models.host_openai_compatible import _DEFAULT_REQUEST_TIMEOUT_S

    # Ollama loads a model into VRAM on the first request; a 120 s cap made
    # 7B/8B models fail to load on this workstation (measured 108-120+ s).
    assert _DEFAULT_REQUEST_TIMEOUT_S >= 600
    assert OpenAICompatibleLocalModelHost("ollama")._timeout_s >= 600


def test_http_error_body_is_surfaced_to_the_caller() -> None:
    import pytest

    from orion.models.host_openai_compatible import LocalEndpointError

    with Endpoint(
        fail_status=500,
        fail_body='{"error":"timed out waiting for llama-server to start"}',
    ) as endpoint:
        host = OpenAICompatibleLocalModelHost("ollama", endpoint=endpoint.url)
        profile = ModelProfile(
            profile_id="local-tiny",
            base_model=BaseModelRef(identity="tiny", backend="ollama"),
            compatibility={"endpoint": endpoint.url},
        )
        host.load(profile)

        with pytest.raises(LocalEndpointError, match="timed out waiting for llama-server"):
            host.stream_chat([{"role": "user", "content": "hi"}], on_delta=lambda _d: None)


def test_llama_cpp_backend_is_supported_with_llama_server_default_endpoint():
    host = OpenAICompatibleLocalModelHost("llama_cpp")
    assert host.backend == "llama_cpp"
    assert host.endpoint == "http://127.0.0.1:8080/v1"
    assert host.is_mock is False


def test_llama_cpp_backend_streams_through_an_explicit_loopback_endpoint():
    with Endpoint() as endpoint:
        host = OpenAICompatibleLocalModelHost("llama_cpp", endpoint=endpoint.url)
        profile = ModelProfile(
            profile_id="llama-cpp-tiny",
            base_model=BaseModelRef(identity="tiny", backend="llama_cpp"),
            compatibility={"endpoint": endpoint.url},
        )
        host.load(profile)
        chunks: list[str] = []
        host.stream_chat([{"role": "user", "content": "hi"}], on_delta=chunks.append)
        assert "".join(chunks) == "hello"


# -- memory exhaustion, disconnects and recovery --------------------------


def _loaded_host(endpoint: Endpoint) -> OpenAICompatibleLocalModelHost:
    host = OpenAICompatibleLocalModelHost("ollama", endpoint=endpoint.url)
    profile = ModelProfile(
        profile_id="local-tiny",
        base_model=BaseModelRef(identity="tiny", backend="ollama"),
        compatibility={"endpoint": endpoint.url},
    )
    host.load(profile)
    return host


def test_http_out_of_memory_error_is_typed_and_actionable():
    import pytest

    from orion.models.errors import ModelOutOfMemoryError

    with Endpoint(
        fail_status=500,
        fail_body='{"error":"CUDA error: out of memory"}',
    ) as endpoint:
        host = _loaded_host(endpoint)
        with pytest.raises(ModelOutOfMemoryError, match="ran out of memory"):
            host.stream_chat([{"role": "user", "content": "hi"}], on_delta=lambda _d: None)
        assert "out of memory" in (host._last_error or "").lower()


def test_stream_error_event_is_not_silently_ignored():
    import pytest

    from orion.models.errors import ModelOutOfMemoryError
    from orion.models.host_openai_compatible import LocalEndpointError

    with Endpoint(
        stream_lines=[b'data: {"error":{"message":"CUDA error: out of memory"}}\n\n']
    ) as endpoint:
        host = _loaded_host(endpoint)
        with pytest.raises(ModelOutOfMemoryError):
            host.stream_chat([{"role": "user", "content": "hi"}], on_delta=lambda _d: None)

    with Endpoint(
        stream_lines=[b'data: {"error":{"message":"model failed to load"}}\n\n']
    ) as endpoint:
        host = _loaded_host(endpoint)
        with pytest.raises(LocalEndpointError, match="model failed to load"):
            host.stream_chat([{"role": "user", "content": "hi"}], on_delta=lambda _d: None)


def test_truncated_stream_is_reported_not_treated_as_success():
    import pytest

    from orion.models.host_openai_compatible import LocalEndpointError

    with Endpoint(
        stream_lines=[b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n']
    ) as endpoint:
        host = _loaded_host(endpoint)
        chunks: list[str] = []
        with pytest.raises(LocalEndpointError, match="ended before the response completed"):
            host.stream_chat([{"role": "user", "content": "hi"}], on_delta=chunks.append)
        assert chunks == ["partial"]
        assert host.describe_runtime().details["connection"] == "disconnected"


def test_finish_reason_without_done_marker_is_a_complete_stream():
    with Endpoint(
        stream_lines=[
            b'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}\n\n'
        ]
    ) as endpoint:
        host = _loaded_host(endpoint)
        chunks: list[str] = []
        host.stream_chat([{"role": "user", "content": "hi"}], on_delta=chunks.append)
        assert chunks == ["done"]


def test_cancelled_stream_is_not_reported_as_truncated():
    with Endpoint(
        stream_lines=[b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n']
    ) as endpoint:
        host = _loaded_host(endpoint)
        cancel = threading.Event()

        def on_delta(_chunk: str) -> None:
            cancel.set()

        host.stream_chat(
            [{"role": "user", "content": "hi"}], on_delta=on_delta, cancel_event=cancel
        )
        assert cancel.is_set()


def test_host_reports_busy_while_streaming_and_recovers_after_server_returns():
    with Endpoint() as endpoint:
        host = _loaded_host(endpoint)
        busy_seen: list[bool] = []
        host.stream_chat(
            [{"role": "user", "content": "hi"}],
            on_delta=lambda _d: busy_seen.append(host.is_busy),
        )
        assert busy_seen == [True]
        assert host.is_busy is False

        # The endpoint stops reporting the model: recovery must fail visibly.
        endpoint.models.clear()
        assert host.recover() is False
        assert host.state.value == "failed"
        assert host.describe_runtime().details["connection"] == "disconnected"

        # It comes back: recovery re-establishes the profile honestly.
        endpoint.models.append("tiny")
        assert host.recover() is True
        assert host.state.value == "ready"
        assert host.describe_runtime().details["connection"] == "connected"
