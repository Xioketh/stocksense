"""A fake embedder for tests: no Gemini, no key, no cost, same result every run.

Each word goes to one of the 768 positions (picked by a hash), so texts that
share words get close vectors: "Basmati rice 1kg" is near "basmati rice".
That is enough to test ranking, thresholds and SQL. It does NOT understand
typos or synonyms; only the retrieval eval with real Gemini measures that.
"""

import hashlib
import math
import re

from app.rag.embedder import EMBEDDING_DIMENSIONS

_WORD = re.compile(r"[a-z0-9]+")


def fake_vector(text: str) -> list[float]:
    vector = [0.0] * EMBEDDING_DIMENSIONS
    for word in _WORD.findall(text.lower()):
        # md5, not hash(): Python's hash() changes between runs.
        position = int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBEDDING_DIMENSIONS
        vector[position] += 1.0
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:  # no words at all: any fixed direction, never all zeros
        vector[0], norm = 1.0, 1.0
    return [v / norm for v in vector]


class FakeEmbedder:
    def __init__(self, model: str = "fake-embedding") -> None:
        self.model = model
        self.document_calls: list[list[str]] = []  # so tests can check what was embedded
        self.query_calls: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.document_calls.append(list(texts))
        return [fake_vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        return fake_vector(text)
