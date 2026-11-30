"""Turn text into vectors with Gemini's embedding model.

gemini-embedding-2 has no task_type parameter: the TEXT carries a task prefix.
Products are the "documents" and invoice wording is the "query", so the two sides
get different prefixes. Both formats live here, in one place: a product embedded
with one format and searched with another gives worse scores without any error.
"""

import logging
import math
from typing import Protocol

from google import genai
from google.genai import errors, types

from app.config import Settings

logger = logging.getLogger(__name__)

# The size of every vector. NOT a setting: the table column is vector(768),
# so changing this is a schema change (drop the table, run embed-sync again).
EMBEDDING_DIMENSIONS = 768

EMBED_TIMEOUT_SECONDS = 30
EMBED_ATTEMPTS = 3  # the first try + 2 retries (same idea as the chat model)
# Texts per request. Small batches keep one failure small and stay far below API limits.
MAX_BATCH = 100
# Product names and invoice lines are short. This caps the cost of odd input
# (for example a whole paragraph in an invoice line).
MAX_TEXT_CHARS = 200


def document_text(name: str) -> str:
    """How a PRODUCT is embedded (the thing being searched)."""
    return f"title: none | text: {name}"


def query_text(text: str) -> str:
    """How INVOICE WORDING is embedded (the search itself)."""
    return f"task: search result | query: {text}"


class EmbeddingError(Exception):
    """Embedding failed. No fallback vector: a fake vector would give fake matches."""


class Embedder(Protocol):
    """What the store, the sync and the tool need. Tests use a fake with the same shape."""

    model: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class GeminiEmbedder:
    def __init__(self, client: genai.Client, model: str) -> None:
        self._client = client
        self.model = model

    @classmethod
    def from_settings(cls, settings: Settings) -> "GeminiEmbedder":
        client = genai.Client(
            api_key=settings.google_api_key.get_secret_value(),
            http_options=types.HttpOptions(
                timeout=EMBED_TIMEOUT_SECONDS * 1000,  # this SDK counts in MILLISECONDS
                # Retries 408/429/5xx with backoff; a 400 (our bug) is not retried.
                retry_options=types.HttpRetryOptions(attempts=EMBED_ATTEMPTS),
            ),
        )
        return cls(client, settings.embedding_model)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), MAX_BATCH):
            batch = texts[start : start + MAX_BATCH]
            vectors.extend(self._embed([document_text(_clip(t)) for t in batch]))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed([query_text(_clip(text))])[0]

    def _embed(self, texts: list[str]) -> list[list[float]]:
        # ONE Content per text. A plain list of strings is merged by the SDK into ONE
        # content for gemini-embedding-2 (it is multimodal), which returns ONE vector
        # for all the texts together. The count check below would catch that too.
        contents = [types.Content(parts=[types.Part(text=t)]) for t in texts]
        try:
            response = self._client.models.embed_content(
                model=self.model,
                contents=contents,
                config=types.EmbedContentConfig(output_dimensionality=EMBEDDING_DIMENSIONS),
            )
        except errors.APIError as exc:
            logger.warning(
                "embedding failed",
                extra={"model": self.model, "texts": len(texts), "status_code": exc.code},
            )
            raise EmbeddingError(f"Gemini embedding failed (HTTP {exc.code}).") from exc

        vectors = [list(e.values or []) for e in response.embeddings or []]
        # Never trust the response shape blindly (Lesson 4: no silent bad data).
        if len(vectors) != len(texts):
            raise EmbeddingError(f"Asked for {len(texts)} vectors, got {len(vectors)}.")
        for v in vectors:
            if len(v) != EMBEDDING_DIMENSIONS or not all(math.isfinite(x) for x in v):
                raise EmbeddingError(f"Got a bad vector (size {len(v)}).")
        return vectors


def _clip(text: str) -> str:
    """Trim whitespace and cap the length. An empty text is our bug, not Gemini's."""
    value = " ".join(text.split())[:MAX_TEXT_CHARS]
    if not value:
        raise EmbeddingError("Cannot embed an empty text.")
    return value
