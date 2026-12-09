"""Pluggable 1024-dimensional embedding protocol and zero-dependency BLAKE2b hash provider."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from typing import Protocol

_WORD_RE = re.compile(r"\w+", flags=re.UNICODE)


class EmbeddingTransportError(Exception):
    """Raised when a remote or UDS embedding endpoint fails, times out, or returns bad data."""


class EmbeddingProvider(Protocol):
    """Protocol for 1024-dimensional vector providers (hash fallback or BAAI/bge-m3)."""

    @property
    def dimension(self) -> int:
        """Vector dimensionality (must match extensions.vector(1024))."""

    @property
    def model_id(self) -> str:
        """Stable identifier of the embedding vector basis (e.g., 'blake2b-hash-v1' or 'bge-m3')."""

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        timeout_sec: float | None = None,
    ) -> list[list[float]]:
        """Compute L2-normalized embedding vectors for a batch of input texts."""


class DeterministicHashEmbeddingProvider:
    """Zero-dependency signed BLAKE2b feature-hashing provider with zero-norm unit fallback."""

    def __init__(self, dimension: int = 1024) -> None:
        if dimension < 1:
            raise ValueError("dimension must be >= 1")
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_id(self) -> str:
        return "blake2b-hash-v1"

    def _embed_single(self, text: str) -> list[float]:
        lowered = text.casefold().strip()
        words = _WORD_RE.findall(lowered)
        if not words:
            return [1.0] + [0.0] * (self._dimension - 1)

        buckets = [0.0] * self._dimension
        features: list[str] = []
        for word in words:
            features.append(f"w:{word}")
            padded = f"<{word}>"
            for idx in range(max(1, len(padded) - 2)):
                features.append(f"g:{padded[idx : idx + 3]}")

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            raw_val = int.from_bytes(digest, "little", signed=False)
            bucket_idx = raw_val % self._dimension
            sign = 1.0 if ((raw_val >> 63) & 1) == 0 else -1.0
            buckets[bucket_idx] += sign

        norm_sq = sum(val * val for val in buckets)
        if norm_sq <= 0.0:
            return [1.0] + [0.0] * (self._dimension - 1)

        inv_norm = 1.0 / math.sqrt(norm_sq)
        return [round(val * inv_norm, 8) for val in buckets]

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        timeout_sec: float | None = None,
    ) -> list[list[float]]:
        _ = timeout_sec
        return [self._embed_single(t) for t in texts]
