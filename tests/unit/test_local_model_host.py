from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from orion.models.host_openai_compatible import OpenAICompatibleLocalModelHost
from orion.models.profile import BaseModelRef, ModelProfile


class Endpoint:
    def __init__(self, *, fail_status: int | None = None, fail_body: str = "") -> None:
        self.fail_status = fail_status
        self.fail_body = fail_body

    def __enter__(self):
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                body = json.dumps({"data": [{"id": "tiny"}]}).encode()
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
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n')
                self.wfile.write(b"data: [DONE]\n\n")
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
