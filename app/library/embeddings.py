"""Turns text into vectors (lists of numbers) so similar meanings sit close together.

FastEmbed runs a small open model (BAAI/bge-small-en-v1.5, 384 numbers per
text) on the CPU: free, private and with no API quota. It downloads the model
(about 130 MB) the first time. The "hash" embedder is a stand-in for tests.
"""

import hashlib
import math
import re
from functools import lru_cache

from app.core.config import settings

DIMENSIONS = 384


class HashEmbedder:
    """Deterministic word-hashing vectors. Only for tests: no real understanding."""

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * DIMENSIONS
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            vec[int.from_bytes(digest[:4], "big") % DIMENSIONS] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def passages(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def query(self, text: str) -> list[float]:
        return self._vector(text)


class FastEmbedder:
    def __init__(self, model_name: str):
        from fastembed import TextEmbedding  # imported lazily: it loads a model

        self.model = TextEmbedding(model_name)

    def passages(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self.model.passage_embed(texts, batch_size=32)]

    def query(self, text: str) -> list[float]:
        return next(iter(self.model.query_embed(text))).tolist()


@lru_cache
def get_embedder() -> HashEmbedder | FastEmbedder:
    if settings.embedder == "hash":
        return HashEmbedder()
    return FastEmbedder(settings.embedding_model)
