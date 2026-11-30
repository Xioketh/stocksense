"""GeminiEmbedder with a fake Gemini client: what we SEND and how we CHECK the reply.

No network. The real model is measured by the retrieval eval, not here.
"""

import pytest
from google.genai import errors, types

from app.rag.embedder import (
    EMBEDDING_DIMENSIONS,
    MAX_BATCH,
    MAX_TEXT_CHARS,
    EmbeddingError,
    GeminiEmbedder,
)


class FakeModels:
    """Stands in for client.models. Records every call, returns one vector per content."""

    def __init__(self, size: int = EMBEDDING_DIMENSIONS, drop_one: bool = False) -> None:
        self.calls: list[dict] = []
        self.size = size
        self.drop_one = drop_one
        self.error: Exception | None = None

    def embed_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.error:
            raise self.error
        count = len(contents) - 1 if self.drop_one else len(contents)
        return types.EmbedContentResponse(
            embeddings=[types.ContentEmbedding(values=[0.1] * self.size) for _ in range(count)]
        )


class FakeClient:
    def __init__(self, models: FakeModels) -> None:
        self.models = models


def make(models: FakeModels | None = None) -> tuple[GeminiEmbedder, FakeModels]:
    models = models or FakeModels()
    return GeminiEmbedder(FakeClient(models), "gemini-embedding-2"), models


def sent_texts(call: dict) -> list[str]:
    return [c.parts[0].text for c in call["contents"]]


def test_documents_and_queries_get_different_prefixes():
    embedder, models = make()

    embedder.embed_documents(["Basmati rice 1kg"])
    embedder.embed_query("Basmathi Rice 1kg")

    assert sent_texts(models.calls[0]) == ["title: none | text: Basmati rice 1kg"]
    assert sent_texts(models.calls[1]) == ["task: search result | query: Basmathi Rice 1kg"]


def test_each_text_is_its_own_content():
    # A plain list of strings would be merged into ONE content (one vector for all).
    embedder, models = make()

    vectors = embedder.embed_documents(["Rice 5kg", "Sugar 1kg"])

    contents = models.calls[0]["contents"]
    assert all(isinstance(c, types.Content) and len(c.parts) == 1 for c in contents)
    assert len(contents) == 2 and len(vectors) == 2


def test_asks_for_768_dimensions_from_the_configured_model():
    embedder, models = make()

    embedder.embed_query("dhal")

    assert models.calls[0]["model"] == "gemini-embedding-2"
    assert models.calls[0]["config"].output_dimensionality == EMBEDDING_DIMENSIONS


def test_large_lists_are_sent_in_batches():
    embedder, models = make()

    vectors = embedder.embed_documents([f"product {i}" for i in range(MAX_BATCH * 2 + 5)])

    assert [len(c["contents"]) for c in models.calls] == [MAX_BATCH, MAX_BATCH, 5]
    assert len(vectors) == MAX_BATCH * 2 + 5


def test_text_is_trimmed_and_capped():
    embedder, models = make()

    embedder.embed_query("  Red   dhal\n500g  " + "x" * 500)

    query = sent_texts(models.calls[0])[0].removeprefix("task: search result | query: ")
    assert query.startswith("Red dhal 500g ")
    assert len(query) == MAX_TEXT_CHARS


def test_empty_text_is_refused_before_any_call():
    embedder, models = make()

    with pytest.raises(EmbeddingError, match="empty"):
        embedder.embed_query("   ")
    assert models.calls == []


def test_missing_vector_is_an_error_not_a_shorter_list():
    embedder, _ = make(FakeModels(drop_one=True))

    with pytest.raises(EmbeddingError, match="Asked for 2 vectors, got 1"):
        embedder.embed_documents(["Rice 5kg", "Sugar 1kg"])


def test_wrong_vector_size_is_an_error():
    embedder, _ = make(FakeModels(size=3072))

    with pytest.raises(EmbeddingError, match="size 3072"):
        embedder.embed_query("rice")


def test_api_errors_become_embedding_errors():
    models = FakeModels()
    models.error = errors.APIError(429, {"error": {"message": "quota", "status": "RESOURCE"}})
    embedder, _ = make(models)

    with pytest.raises(EmbeddingError, match="HTTP 429"):
        embedder.embed_query("rice")
