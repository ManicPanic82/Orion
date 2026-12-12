"""Deterministic, dependency-free text embeddings for hybrid memory recall.

The default embedder is signed feature hashing over word unigrams/bigrams and
character 3-5 grams. It is a lexical-fuzzy representation, not a semantic one:
it spans spelling variants, punctuation and word order that FTS5 tokenisation
loses. A model-backed embedder can replace it behind the same protocol without
changing the store or the retrieval code.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

__all__ = [
    "EmbeddingProvider",
    "HashedNgramEmbedder",
    "OpenAICompatibleEmbeddingProvider",
    "cosine_similarity",
]

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_MAX_EMBEDDED_CHARS = 2_000


class EmbeddingProvider(Protocol):
    """Anything that maps text to a fixed-length, comparable vector."""

    name: str
    dimension: int

    def embed(self, text: str) -> tuple[float, ...]: ...


class HashedNgramEmbedder:
    """Signed feature hashing, stable across processes and runs.

    ``hashlib.blake2b`` is used instead of ``hash`` because Python salts string
    hashes per process, which would make stored vectors incomparable after a
    restart.
    """

    name = "hashed-ngram-v1"

    def __init__(self, dimension: int = 256) -> None:
        self.dimension = max(32, int(dimension))

    def embed(self, text: str) -> tuple[float, ...]:
        vector = [0.0] * self.dimension
        normalized = " ".join(str(text or "").lower().split())[:_MAX_EMBEDDED_CHARS]
        tokens = _TOKEN_RE.findall(normalized)
        if not tokens:
            return tuple(vector)
        features = [f"w:{token}" for token in tokens]
        features.extend(
            f"b:{left}_{right}" for left, right in zip(tokens, tokens[1:], strict=False)
        )
        squashed = " ".join(tokens)
        for size in (3, 4, 5):
            features.extend(
                f"c{size}:{squashed[index : index + size]}"
                for index in range(max(0, len(squashed) - size + 1))
            )
        for feature in features:
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimension
            vector[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            return tuple(vector)
        return tuple(value / norm for value in vector)


class OpenAICompatibleEmbeddingProvider:
    """Optional local OpenAI-compatible embeddings provider.

    Only loopback endpoints are accepted because memory text can contain
    private personal context. The transport is injectable for deterministic
    tests and alternate local runtimes. The default endpoint contract is
    POST {endpoint}/embeddings with {model, input}.
    """

    name = "openai-compatible-local"

    def __init__(
        self,
        endpoint: str,
        model: str,
        dimension: int,
        *,
        timeout_s: float = 15.0,
        transport: Callable[[str, dict[str, object], float], Mapping[str, object]] | None = None,
    ) -> None:
        import ipaddress

        parsed = urlsplit(endpoint)
        host = (parsed.hostname or "").lower()
        is_loopback = host == "localhost"
        with contextlib.suppress(ValueError):
            is_loopback = is_loopback or ipaddress.ip_address(host).is_loopback
        if parsed.scheme not in {"http", "https"} or not is_loopback:
            raise ValueError("embedding endpoint must use a loopback host")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("embedding endpoint cannot contain credentials, query, or fragment")
        if not model.strip():
            raise ValueError("embedding model must not be empty")
        if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension < 1:
            raise ValueError("embedding dimension must be a positive integer")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and positive")
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.dimension = dimension
        self.name = (
            "openai-compatible-local:"
            + hashlib.sha256(f"{model}:{dimension}".encode()).hexdigest()[:16]
        )
        self.timeout_s = float(timeout_s)
        self._transport = transport or self._request

    def _request(
        self, url: str, payload: dict[str, object], timeout_s: float
    ) -> Mapping[str, object]:
        request = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        class _NoRedirectHandler(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, new_url):
                return None

        # Memory content must never escape through environment proxies or a
        # redirect, even though the configured origin is loopback-only.
        opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
        try:
            with opener.open(request, timeout=timeout_s) as response:
                result = json.loads(response.read(8 * 1024 * 1024))
        except (OSError, URLError, ValueError) as exc:
            raise RuntimeError(f"local embedding request failed: {exc}") from exc
        if not isinstance(result, Mapping):
            raise ValueError("embedding response must be an object")
        return result

    def embed(self, text: str) -> tuple[float, ...]:
        value = str(text or "")[:_MAX_EMBEDDED_CHARS]
        response = self._transport(
            f"{self.endpoint}/embeddings",
            {"model": self.model, "input": value},
            self.timeout_s,
        )
        if not isinstance(response, Mapping):
            raise ValueError("embedding response must be an object")
        raw: object = response.get("embedding")
        if raw is None:
            data = response.get("data")
            if isinstance(data, list) and data and isinstance(data[0], Mapping):
                raw = data[0].get("embedding")
        if not isinstance(raw, (list, tuple)) or len(raw) != self.dimension:
            raise ValueError(
                f"embedding response dimension must be exactly {self.dimension}"
            )
        vector: list[float] = []
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError("embedding values must be finite numbers")
            number = float(item)
            if not math.isfinite(number):
                raise ValueError("embedding values must be finite numbers")
            vector.append(number)
        norm = math.sqrt(sum(item * item for item in vector))
        if norm == 0.0:
            raise ValueError("embedding response cannot be a zero vector")
        return tuple(item / norm for item in vector)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity of two equal-length vectors; 0.0 when not comparable."""
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)
