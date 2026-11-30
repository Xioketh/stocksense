"""ProductMatcher: the threshold and the "clear match" rule, on the REAL table.

Fake-embedder scores are easy to work out by hand (shared words / lengths):
    "basmati rice" vs "Basmati rice 1kg" = 0.816,  vs "Rice 5kg" = 0.5
    "rice"         vs "Rice 5kg"         = 0.707,  vs "Basmati rice 1kg" = 0.577
"""

import pytest

from app.rag.matcher import ProductMatcher
from app.rag.store import EmbeddingRow, EmbeddingStore
from tests.fake_embedder import FakeEmbedder, fake_vector

PRODUCTS = [
    ("RICE-5", "Rice 5kg"),
    ("BASMATI-1", "Basmati rice 1kg"),
    ("DHAL-500", "Dhal 500g"),
    ("SUGAR-1", "Sugar 1kg"),
]


@pytest.fixture
def filled(store: EmbeddingStore) -> EmbeddingStore:
    store.upsert([EmbeddingRow(s, n, FakeEmbedder().model, fake_vector(n)) for s, n in PRODUCTS])
    return store


def matcher(store: EmbeddingStore, min_score: float = 0.4, min_gap: float = 0.05):
    return ProductMatcher(FakeEmbedder(), store, min_score=min_score, min_gap=min_gap)


def test_a_clear_winner_is_a_clear_match(filled: EmbeddingStore):
    result = matcher(filled).suggest("basmati rice")

    assert [m.sku for m in result.matches] == ["BASMATI-1", "RICE-5"]
    assert result.clear_match.sku == "BASMATI-1"


def test_products_below_the_threshold_are_dropped(filled: EmbeddingStore):
    result = matcher(filled, min_score=0.6).suggest("basmati rice")

    assert [m.sku for m in result.matches] == ["BASMATI-1"]


def test_two_close_products_are_not_a_clear_match(filled: EmbeddingStore):
    # rice: 0.707 vs 0.577, a gap of 0.13
    result = matcher(filled, min_gap=0.2).suggest("rice")

    assert [m.sku for m in result.matches] == ["RICE-5", "BASMATI-1"]
    assert result.clear_match is None


def test_the_gap_counts_a_runner_up_below_the_threshold(filled: EmbeddingStore):
    # Only RICE-5 passes 0.6, but BASMATI-1 (0.577) is still close behind it.
    result = matcher(filled, min_score=0.6, min_gap=0.2).suggest("rice")

    assert [m.sku for m in result.matches] == ["RICE-5"]
    assert result.clear_match is None


def test_nothing_similar_gives_no_matches(filled: EmbeddingStore):
    result = matcher(filled).suggest("holiday greeting card")

    assert result.matches == []
    assert result.clear_match is None


def test_an_empty_table_gives_no_matches(store: EmbeddingStore):
    result = matcher(store).suggest("rice")

    assert result.matches == [] and result.clear_match is None


def test_the_query_side_is_embedded_as_a_query():
    embedder = FakeEmbedder()

    class NoStore:
        def search(self, query, model, limit):
            return []

    ProductMatcher(embedder, NoStore(), min_score=0.5, min_gap=0.05).suggest("Red dhal 500g")

    assert embedder.query_calls == ["Red dhal 500g"]
    assert embedder.document_calls == []
