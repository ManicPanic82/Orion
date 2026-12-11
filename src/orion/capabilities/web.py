"""Bounded, SSRF-protected web research capabilities for Orion.

Network access is read-only and bounded. Every target is resolved once, its
addresses are validated as public, and the connection is pinned to the
validated address while TLS still verifies the original hostname - a redirect
or a second DNS answer cannot pivot to a loopback/private target.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any, Protocol

from orion.capabilities.models import Capability, IdempotencyClass, RiskLevel

__all__ = [
    "DuckDuckGoHtmlProvider",
    "WebCapabilities",
    "WebSearchProvider",
    "validate_public_url",
]

_MAX_FETCH_BYTES = 262_144
_DEFAULT_MAX_CHARS = 8_000
_MAX_CHARS_CAP = 16_000
_DEFAULT_TIMEOUT_S = 10.0
_MAX_RESULTS_CAP = 10
_MAX_REDIRECTS = 5
_SEARCH_ATTEMPTS = 3
_SEARCH_BACKOFF_S = 0.5
_SEARCH_BACKOFF_MAX_S = 2.0
_SEARCH_CACHE_LIMIT = 32
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_RETRYABLE_STATUS = {202, 429}
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|password|secret|token)\s*[:=]\s*['\"]?([^\s'\"]+)"
    r"|bearer\s+[a-z0-9._-]{8,}|sk-[a-z0-9]{10,}"
)


def _redact(text: str) -> str:
    return _SECRET_RE.sub("[redacted]", text)


def _is_non_public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _resolve_public_addresses(host: str, port: int) -> list[str]:
    """Resolve once and return only validated public addresses.

    The caller connects to these exact addresses, so the name is never resolved
    a second time between validation and connection.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"could not resolve hostname: {host}") from exc
    addresses: list[str] = []
    for entry in infos:
        raw_ip = str(entry[4][0]).split("%", 1)[0]
        if _is_non_public(ipaddress.ip_address(raw_ip)):
            raise ValueError(f"refusing non-public target address for {host}")
        if raw_ip not in addresses:
            addresses.append(raw_ip)
    if not addresses:
        raise ValueError(f"no addresses resolved for hostname: {host}")
    return addresses


def _validated_target(url: str) -> tuple[str, str, int, list[str]]:
    """Validate ``url`` and return it with its host, port and pinned addresses."""
    candidate = str(url or "").strip()
    parsed = urllib.parse.urlparse(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("url must use http or https with a valid hostname")
    if parsed.username or parsed.password:
        raise ValueError("url must not contain embedded credentials")
    host = parsed.hostname
    if host.lower() in {"localhost", "localhost.localdomain"}:
        raise ValueError("refusing loopback or local hostname")
    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        addresses = _resolve_public_addresses(host, port)
    else:
        if _is_non_public(literal):
            raise ValueError(f"refusing non-public target address for {host}")
        addresses = [str(literal)]
    return candidate, host, port, addresses


def validate_public_url(url: str) -> str:
    """Validate that ``url`` is HTTP(S) and resolves only to public IP addresses."""
    return _validated_target(url)[0]


def _pinned_connection(
    host: str, port: int, *, https: bool, pinned_ip: str, timeout: float
) -> http.client.HTTPConnection:
    """Open a connection to ``pinned_ip`` while addressing ``host``.

    ``HTTPConnection`` stores its socket factory as an instance attribute, so
    overriding it keeps Host handling, and (for HTTPS) SNI and certificate
    verification bound to the original hostname.
    """
    if https:
        connection: http.client.HTTPConnection = http.client.HTTPSConnection(
            host, port, timeout=timeout, context=ssl.create_default_context()
        )
    else:
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
    connection._create_connection = (  # type: ignore[attr-defined]  # noqa: SLF001
        lambda address, timeout=None, source_address=None: socket.create_connection(
            (pinned_ip, address[1]), timeout, source_address
        )
    )
    return connection


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript", "svg"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            text = data.strip()
            if text:
                self._chunks.append(text)

    def text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self._chunks)).strip()


class _DuckDuckGoParser(HTMLParser):
    def __init__(self, max_results: int) -> None:
        super().__init__()
        self._max_results = max_results
        self.results: list[dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._current_title: list[str] = []
        self._current_url = ""
        self._current_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = str(attr_map.get("class") or "")
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._current_title = []
            self._current_url = str(attr_map.get("href") or "")
        elif tag in {"a", "div", "span"} and "result__snippet" in cls:
            self._in_snippet = True
            self._current_snippet = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
        elif tag in {"a", "div", "span"} and self._in_snippet:
            self._in_snippet = False
            title = " ".join(self._current_title).strip()
            snippet = " ".join(self._current_snippet).strip()
            url = _clean_ddg_url(self._current_url)
            if title and url and len(self.results) < self._max_results:
                self.results.append(
                    {
                        "title": _redact(title),
                        "url": url,
                        "snippet": _redact(snippet),
                    }
                )

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._current_title.append(data.strip())
        elif self._in_snippet:
            self._current_snippet.append(data.strip())


def _clean_ddg_url(raw_url: str) -> str:
    parsed = urllib.parse.urlparse(raw_url)
    if parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        target = qs.get("uddg", [""])[0]
        if target:
            return target
    if raw_url.startswith("//"):
        return "https:" + raw_url
    return raw_url


class WebSearchProvider(Protocol):
    """Pluggable search backend; results are title/url/snippet dictionaries."""

    name: str

    def search(self, query: str, *, max_results: int, timeout_s: float) -> list[dict[str, str]]: ...


class DuckDuckGoHtmlProvider:
    """DuckDuckGo's HTML endpoint - keyless, bounded, and retried on transient errors."""

    name = "duckduckgo-html"

    def __init__(
        self,
        opener: Callable[[urllib.request.Request, float], tuple[int, str, bytes]],
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        attempts: int = _SEARCH_ATTEMPTS,
    ) -> None:
        self._opener = opener
        self._sleep = sleep_fn
        self._attempts = max(1, int(attempts))

    def search(self, query: str, *, max_results: int, timeout_s: float) -> list[dict[str, str]]:
        encoded = urllib.parse.urlencode({"q": query})
        request = urllib.request.Request(
            f"https://html.duckduckgo.com/html/?{encoded}",
            headers={"User-Agent": _USER_AGENT},
            method="GET",
        )
        last_error: Exception | None = None
        for attempt in range(self._attempts):
            try:
                status, _content_type, body = self._opener(request, timeout_s)
                code = int(status)
                if code == 200:
                    parser = _DuckDuckGoParser(max_results)
                    parser.feed(body[:_MAX_FETCH_BYTES].decode("utf-8", errors="replace"))
                    return parser.results
                if code not in _RETRYABLE_STATUS and code < 500:
                    raise RuntimeError(f"web search failed with HTTP {code}")
                last_error = RuntimeError(f"web search failed with HTTP {code}")
            except Exception as exc:  # retried below, then reported honestly
                last_error = exc
            if attempt + 1 < self._attempts:
                self._sleep(min(_SEARCH_BACKOFF_S * (2**attempt), _SEARCH_BACKOFF_MAX_S))
        raise RuntimeError(
            f"web search failed after {self._attempts} attempts: {last_error}"
        ) from last_error


class WebCapabilities:
    """Bounded read-only web search and page-fetch capabilities."""

    def __init__(
        self,
        *,
        opener: Callable[[urllib.request.Request, float], tuple[int, str, bytes]] | None = None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        url_validator: Callable[[str], str] = validate_public_url,
        search_provider: WebSearchProvider | None = None,
        domain_policy: Callable[[str], bool] | None = None,
    ) -> None:
        self._validate_url = url_validator
        self._opener = opener or self._default_open
        self._fetch_opener = opener or self._fetch_open
        self._timeout_s = float(timeout_s)
        self._search_provider = search_provider or DuckDuckGoHtmlProvider(self._opener)
        self._search_cache: dict[tuple[str, int], list[dict[str, str]]] = {}
        self._domain_policy = domain_policy

    def _host_allowed(self, url: str) -> bool:
        if self._domain_policy is None:
            return True
        host = urllib.parse.urlparse(str(url or "")).hostname or ""
        return bool(self._domain_policy(host))

    def _default_open(
        self, request: urllib.request.Request, timeout_s: float
    ) -> tuple[int, str, bytes]:
        return self._open(request, timeout_s, domain_policy=None)

    def _fetch_open(
        self, request: urllib.request.Request, timeout_s: float
    ) -> tuple[int, str, bytes]:
        return self._open(request, timeout_s, domain_policy=self._domain_policy)

    def _open(
        self,
        request: urllib.request.Request,
        timeout_s: float,
        *,
        domain_policy: Callable[[str], bool] | None,
    ) -> tuple[int, str, bytes]:
        """Fetch with per-hop validation, pinned IPs, and bounded redirects."""
        url = str(request.full_url)
        headers = dict(request.header_items())
        headers.setdefault("User-Agent", _USER_AGENT)
        for _hop in range(_MAX_REDIRECTS + 1):
            url, host, port, addresses = _validated_target(url)
            if domain_policy is not None and not domain_policy(host):
                raise ValueError(f"domain {host!r} is not allowed by the web policy")
            parsed = urllib.parse.urlparse(url)
            target = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
            connection = _pinned_connection(
                host,
                port,
                https=parsed.scheme.lower() == "https",
                pinned_ip=addresses[0],
                timeout=timeout_s,
            )
            try:
                connection.request("GET", target, headers=headers)
                response = connection.getresponse()
                status = int(response.status)
                location = response.getheader("Location")
                if status in _REDIRECT_CODES and location:
                    url = urllib.parse.urljoin(url, location)
                    continue
                content_type = str(response.getheader("Content-Type") or "")
                body = response.read(_MAX_FETCH_BYTES + 1)
                return status, content_type, body
            finally:
                connection.close()
        raise ValueError("too many redirects")

    def register(self, registry: Any) -> None:
        registry.register(
            Capability(
                capability_id="web.search",
                name="Web Search",
                description="Search the public web for summaries and URLs.",
                idempotency=IdempotencyClass.READ_ONLY,
                risk=RiskLevel.MEDIUM,
                required_scopes=["web.read"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 1, "maxLength": 512},
                        "max_results": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": _MAX_RESULTS_CAP,
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                timeout_s=15.0,
                handler=self.search,
                plan_preparer=lambda inp: (
                    {
                        "query": str(inp.get("query", "")).strip(),
                        "max_results": int(inp.get("max_results", 5)),
                    },
                    f"Search the web for '{str(inp.get('query', '')).strip()[:80]}'",
                ),
                output_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "results": {"type": "array"},
                        "result_count": {"type": "integer"},
                    },
                    "required": ["query", "results", "result_count"],
                },
            )
        )
        registry.register(
            Capability(
                capability_id="web.fetch",
                name="Fetch Web Page",
                description="Fetch and extract bounded text from a public HTTP(S) URL.",
                idempotency=IdempotencyClass.READ_ONLY,
                risk=RiskLevel.MEDIUM,
                required_scopes=["web.read"],
                resource_fields=["url"],
                input_schema={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "minLength": 1, "maxLength": 2_048},
                        "max_chars": {
                            "type": "integer",
                            "minimum": 100,
                            "maximum": _MAX_CHARS_CAP,
                        },
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                timeout_s=15.0,
                handler=self.fetch,
                plan_preparer=lambda inp: (
                    {"url": str(inp.get("url", "")).strip()},
                    f"Fetch public web page {str(inp.get('url', '')).strip()[:100]}",
                ),
                output_schema={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "status_code": {"type": "integer"},
                        "content": {"type": "string"},
                        "truncated": {"type": "boolean"},
                    },
                    "required": ["url", "status_code", "content", "truncated"],
                },
            )
        )

    def search(self, inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("cancelled")
        query = str(inp.get("query", "") or "").strip()
        if not query:
            raise ValueError("query is required")
        max_results = max(1, min(int(inp.get("max_results", 5)), _MAX_RESULTS_CAP))
        key = (query, max_results)
        cached = self._search_cache.get(key)
        if cached is not None:
            results = [dict(item) for item in cached]
        else:
            results = [
                dict(item)
                for item in self._search_provider.search(
                    query, max_results=max_results, timeout_s=self._timeout_s
                )
                if self._host_allowed(str(item.get("url", "")))
            ]
            self._search_cache[key] = [dict(item) for item in results]
            if len(self._search_cache) > _SEARCH_CACHE_LIMIT:
                self._search_cache.pop(next(iter(self._search_cache)))
        return {
            "query": query,
            "results": results,
            "result_count": len(results),
        }

    def fetch(self, inp: dict[str, Any], *, cancel_event: Any = None) -> dict[str, Any]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("cancelled")
        url = self._validate_url(str(inp.get("url", "") or ""))
        if not self._host_allowed(url):
            raise ValueError("the target domain is not allowed by the web policy")
        max_chars = max(100, min(int(inp.get("max_chars", _DEFAULT_MAX_CHARS)), _MAX_CHARS_CAP))
        request = urllib.request.Request(
            url,
            headers={"User-Agent": _USER_AGENT},
            method="GET",
        )
        status, content_type, raw = self._fetch_opener(request, self._timeout_s)
        truncated = len(raw) > _MAX_FETCH_BYTES
        text = raw[:_MAX_FETCH_BYTES].decode("utf-8", errors="replace")
        if "html" in content_type.lower() or "<html" in text[:400].lower():
            extractor = _TextExtractor()
            extractor.feed(text)
            text = extractor.text()
        if len(text) > max_chars:
            text = text[:max_chars]
            truncated = True
        return {
            "url": url,
            "status_code": status,
            "content": _redact(text),
            "truncated": truncated,
        }
