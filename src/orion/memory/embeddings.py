"""Deterministic, dependency-free text embeddings for hybrid memory recall.

The default embedder is signed feature hashing over word unigrams/bigrams and
character 3-5 grams. It is a lexical-fuzzy representation, not a semantic one:
it spans spelling variants, punctuation and word order that FTS5 tokenisation
loses. A model-backed embedder can replace it behind the same protocol without
changing the store or the retrieval code.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from typing import Protocol

__all__ = [
    "EmbeddingProvider",
    "HashedNgramEmbedder",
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
