"""Unit tests for web research, desktop inspection/notify, auto-memory, planner, and mic capture."""

from __future__ import annotations

import urllib.request
from pathlib import Path

import pytest

from orion.agent.planner import RulesPlanner
from orion.capabilities.desktop import DesktopCapabilities, WindowsNotificationSink
from orion.capabilities.registry import CapabilityRegistry
from orion.capabilities.validation import validate_capability_output
from orion.capabilities.web import (
    DuckDuckGoHtmlProvider,
    WebCapabilities,
    validate_public_url,
)
from orion.memory.manager import MemoryManager
from orion.memory.store import MemoryStore
from orion.tasks.models import Objective
from orion.voice.manager import VoiceManager
from orion.voice.models import MicState, Transcription, VoiceSettings
from orion.voice.providers import MockSTTProvider


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///C:/Windows/System32",
        "http://localhost:8080/admin",
        "http://127.0.0.1:8000",
        "http://192.168.1.10/status",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/admin",
        "http://[::ffff:127.0.0.1]/admin",
        "https://user:pass@example.com",
    ],
)
def test_validate_public_url_rejects_local_and_unsafe_targets(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_public_url(bad_url)


def test_default_fetch_refuses_a_redirect_to_a_private_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Response:
        status = 302

        @staticmethod
        def getheader(name: str) -> str | None:
            return {"Location": "http://127.0.0.1/secret"}.get(name)

        @staticmethod
        def read(_size: int) -> bytes:
            return b""

    class _Connection:
        @staticmethod
        def request(*_args: object, **_kwargs: object) -> None:
            return None

        @staticmethod
        def getresponse() -> _Response:
            return _Response()

        @staticmethod
        def close() -> None:
            return None

    monkeypatch.setattr(
        "orion.capabilities.web._pinned_connection",
        lambda *_args, **_kwargs: _Connection(),
    )
    monkeypatch.setattr(
        "orion.capabilities.web.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (2, 1, 6, "", ("93.184.216.34", port)),
        ],
    )
    capabilities = WebCapabilities()
    with pytest.raises(ValueError, match="non-public"):
        capabilities._default_open(urllib.request.Request("https://example.com/"), 1.0)


def test_search_retries_transient_errors_and_caches_results() -> None:
    calls: list[int] = []
    sleeps: list[float] = []
    responses = iter(
        [
            (500, "text/html", b"server error"),
            (
                200,
                "text/html",
                b'<a class="result__a" href="https://example.org/doc">Doc</a>'
                b'<a class="result__snippet">Snippet</a>',
            ),
        ]
    )

    def opener(_request: object, _timeout: float) -> tuple[int, str, bytes]:
        calls.append(1)
        return next(responses)

    capabilities = WebCapabilities(
        opener=opener,
        search_provider=DuckDuckGoHtmlProvider(opener, sleep_fn=sleeps.append),
    )
    first = capabilities.search({"query": "q", "max_results": 3})

    assert sleeps == [0.5]
    assert first["result_count"] == 1
    assert first["results"][0]["url"] == "https://example.org/doc"

    before = len(calls)
    second = capabilities.search({"query": "q", "max_results": 3})
    assert len(calls) == before  # served from the per-instance cache
    assert second == first


def test_search_provider_interface_is_injectable() -> None:
    class _Provider:
        name = "fake"
        queries: list[tuple[str, int]] = []

        def search(self, query: str, *, max_results: int, timeout_s: float) -> list[dict[str, str]]:
            self.queries.append((query, max_results))
            return [{"title": "T", "url": "https://example.org", "snippet": "S"}]

    provider = _Provider()
    capabilities = WebCapabilities(search_provider=provider)
    result = capabilities.search({"query": "hello", "max_results": 2})

    assert provider.queries == [("hello", 2)]
    assert result["result_count"] == 1


def test_pinned_connection_connects_to_the_validated_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[tuple[str, int]] = []

    class _Socket:
        pass

    def fake_create_connection(address, timeout=None, source_address=None):
        recorded.append(address)
        return _Socket()

    monkeypatch.setattr("orion.capabilities.web.socket.create_connection", fake_create_connection)
    from orion.capabilities.web import _pinned_connection

    connection = _pinned_connection(
        "example.com", 80, https=False, pinned_ip="93.184.216.34", timeout=1.0
    )
    try:
        connection._create_connection(("example.com", 80), 1.0, None)
    finally:
        connection.close()

    assert recorded == [("93.184.216.34", 80)]


def test_web_fetch_extracts_text_redacts_and_truncates() -> None:
    html = (
        b"<html><head><script>secret()</script></head>"
        b"<body><h1>Hello Orion</h1><p>api_key=supersecret12345</p></body></html>"
    )
    caps = WebCapabilities(
        opener=lambda _req, _timeout: (200, "text/html; charset=utf-8", html),
        url_validator=lambda url: url,
    )
    result = caps.fetch({"url": "https://example.com", "max_chars": 120})
    assert result["status_code"] == 200
    assert "Hello Orion" in result["content"]
    assert "supersecret12345" not in result["content"]
    assert "secret()" not in result["content"]


def test_web_search_parses_duckduckgo_results() -> None:
    html = (
        b'<div class="result">'
        b'<a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fdoc">'
        b"Example Doc</a>"
        b'<a class="result__snippet">Useful summary here.</a>'
        b"</div>"
    )
    caps = WebCapabilities(opener=lambda _req, _timeout: (200, "text/html", html))
    result = caps.search({"query": "example doc", "max_results": 3})
    assert result["result_count"] == 1
    assert result["results"][0]["title"] == "Example Doc"
    assert result["results"][0]["url"] == "https://example.org/doc"
    assert result["results"][0]["snippet"] == "Useful summary here."


def test_registered_capability_outputs_match_their_declared_schemas(tmp_path: Path) -> None:
    registry = CapabilityRegistry()
    WebCapabilities(
        opener=lambda _req, _timeout: (200, "text/html", b"<html><body>Hello</body></html>")
    ).register(registry)
    DesktopCapabilities(
        notification_sink=lambda _title, _message, _priority: True,
        workspace_root=tmp_path,
    ).register(registry)

    requests = {
        "web.search": {"query": "q", "max_results": 2},
        "web.fetch": {"url": "https://example.com"},
        "desktop.system_info": {},
        "desktop.notify": {"title": "Orion", "message": "hi"},
    }
    for capability_id, arguments in requests.items():
        capability = registry.get(capability_id)
        output = capability.handler(dict(arguments))
        assert validate_capability_output(capability.output_schema, output) == [], capability_id


def test_web_domain_policy_blocks_fetch_and_filters_search() -> None:
    html = (
        b'<a class="result__a" href="https://blocked.test/x">Blocked</a>'
        b'<a class="result__snippet">S1</a>'
        b'<a class="result__a" href="https://docs.example.org/y">Allowed</a>'
        b'<a class="result__snippet">S2</a>'
    )
    capabilities = WebCapabilities(
        opener=lambda _req, _timeout: (200, "text/html", html),
        url_validator=lambda url: url,
        domain_policy=lambda host: host.endswith("example.org"),
    )

    result = capabilities.search({"query": "q"})

    assert [item["url"] for item in result["results"]] == ["https://docs.example.org/y"]
    with pytest.raises(ValueError, match="not allowed"):
        capabilities.fetch({"url": "https://example.net/page"})


def test_desktop_system_info_and_notify(tmp_path: Path) -> None:
    delivered: list[tuple[str, str]] = []
    caps = DesktopCapabilities(
        notification_sink=lambda title, msg, _prio: delivered.append((title, msg)) or True,
        workspace_root=tmp_path,
    )
    info = caps.system_info({})
    assert info["cpu_count"] >= 1
    assert info["disk_free_gb"] >= 0
    assert info["os"]

    notified = caps.notify({"title": "Orion", "message": "Build finished"})
    assert notified == {"delivered": True, "title": "Orion", "message": "Build finished"}
    assert delivered == [("Orion", "Build finished")]

    no_sink = DesktopCapabilities(notification_sink=None, workspace_root=tmp_path)
    assert no_sink.notify({"title": "Orion", "message": "Ping"})["delivered"] is False


def test_windows_notification_sink_uses_env_vars_not_interpolation() -> None:
    captured: dict[str, object] = {}

    class _Result:
        returncode = 0

    def fake_runner(cmd, *, env, timeout):
        captured["cmd"] = cmd
        captured["env"] = env
        captured["timeout"] = timeout
        return _Result()

    sink = WindowsNotificationSink(runner=fake_runner)
    ok = sink("Title $(whoami)", "Body & <test>")
    assert ok is True
    assert captured["env"]["ORION_NOTIFY_TITLE"] == "Title $(whoami)"
    assert captured["env"]["ORION_NOTIFY_BODY"] == "Body & <test>"
    assert "$(whoami)" not in " ".join(captured["cmd"])


def test_rules_planner_routes_natural_language_capabilities() -> None:
    planner = RulesPlanner()
    caps = [
        "echo",
        "web.search",
        "web.fetch",
        "desktop.system_info",
        "desktop.notify",
        "files.list",
    ]
    assert (
        planner.plan(Objective(request="search the web for PySide6"), caps)[0].capability_id
        == "web.search"
    )
    assert (
        planner.plan(Objective(request="fetch https://example.com"), caps)[0].capability_id
        == "web.fetch"
    )
    assert (
        planner.plan(Objective(request="check system info"), caps)[0].capability_id
        == "desktop.system_info"
    )
    assert (
        planner.plan(Objective(request="notify me that tests passed"), caps)[0].capability_id
        == "desktop.notify"
    )
    assert planner.plan(Objective(request="list files"), caps)[0].capability_id == "files.list"


def test_auto_memory_extraction_stores_facts_dedups_and_blocks_secrets(tmp_path: Path) -> None:
    mgr = MemoryManager(MemoryStore(tmp_path / "mem.db"))
    rec = mgr.extract_and_store_from_text("Remember that my desk PC uses a GTX 1660")
    assert rec is not None
    assert "GTX 1660" in rec.content
    assert mgr.extract_and_store_from_text("Remember that my desk PC uses a GTX 1660") is None
    assert mgr.extract_and_store_from_text("Remember that my api_key=sk-1234567890abcdef") is None


def test_voice_manager_mic_capture_lifecycle_and_honest_failure() -> None:
    class _FakeMic:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.started = False
            self.stopped = False

        def start(self) -> None:
            if self.fail:
                raise RuntimeError("no microphone")
            self.started = True

        def stop(self) -> bytes:
            self.stopped = True
            return b"RIFFfakewav"

    stt = MockSTTProvider()
    mgr = VoiceManager(
        stt=stt,
        settings=VoiceSettings(mic_enabled=True, push_to_talk_enabled=True),
        mic_capture=_FakeMic(),
    )
    assert mgr.push_to_talk_start() is True
    assert mgr.mic_state is MicState.LISTENING
    transcript = mgr.push_to_talk_stop()
    assert isinstance(transcript, Transcription)
    assert mgr.mic_state is MicState.IDLE

    failing = VoiceManager(
        stt=stt,
        settings=VoiceSettings(mic_enabled=True, push_to_talk_enabled=True),
        mic_capture=_FakeMic(fail=True),
    )
    assert failing.push_to_talk_start() is False
    assert failing.mic_state is MicState.ERROR
    assert "no microphone" in (failing.last_error or "")
