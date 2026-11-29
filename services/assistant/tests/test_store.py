"""EmbeddingStore against REAL pgvector (the db-test container).

Vectors come from the fake embedder, so these tests check the SQL, the ordering,
the model filter and the safety checks, not Gemini's quality.
"""

import pytest
from psycopg_pool import ConnectionPool

from app.rag.embedder import EMBEDDING_DIMENSIONS
from app.rag.store import EmbeddingRow, EmbeddingStore, StoreSetupError, to_vector_literal
from tests.fake_embedder import fake_vector

MODEL = "fake-embedding"


def row(sku: str, name: str, model: str = MODEL) -> EmbeddingRow:
    return EmbeddingRow(sku=sku, name=name, model=model, embedding=fake_vector(name))


def test_setup_is_safe_to_run_again(store: EmbeddingStore):
    store.setup()  # the fixture already ran it once

    assert store.stored() == {}


def test_search_returns_the_closest_products_first(store: EmbeddingStore):
    store.upsert(
        [
            row("RICE-5", "Rice 5kg"),
            row("BASMATI-1", "Basmati rice 1kg"),
            row("DHAL-500", "Dhal 500g"),
        ]
    )

    matches = store.search(fake_vector("basmati rice"), MODEL, limit=3)

    assert [m.sku for m in matches] == ["BASMATI-1", "RICE-5", "DHAL-500"]
    assert matches[0].score > matches[1].score > matches[2].score
    assert all(-1 <= m.score <= 1 for m in matches)


def test_search_respects_the_limit(store: EmbeddingStore):
    store.upsert([row(f"P-{i}", f"Product {i}") for i in range(5)])

    assert len(store.search(fake_vector("product"), MODEL, limit=3)) == 3


def test_search_ignores_vectors_from_another_model(store: EmbeddingStore):
    store.upsert([row("RICE-5", "Rice 5kg"), row("OLD-1", "Rice 5kg", model="old-model")])

    matches = store.search(fake_vector("rice"), MODEL)

    assert [m.sku for m in matches] == ["RICE-5"]


def test_upsert_replaces_a_renamed_product(store: EmbeddingStore):
    store.upsert([row("OIL-1", "Coconut oil 1L")])
    store.upsert([row("OIL-1", "Coconut oil 1 litre bottle")])

    assert store.stored()["OIL-1"].name == "Coconut oil 1 litre bottle"
    assert len(store.stored()) == 1


def test_delete_removes_only_the_given_skus(store: EmbeddingStore):
    store.upsert([row("RICE-5", "Rice 5kg"), row("SUGAR-1", "Sugar 1kg")])

    assert store.delete(["RICE-5", "NOT-THERE"]) == 1
    assert set(store.stored()) == {"SUGAR-1"}


def test_vector_literal_checks_size_and_numbers():
    assert to_vector_literal([0.5] * EMBEDDING_DIMENSIONS).startswith("[0.5,0.5,")
    with pytest.raises(ValueError, match="expected 768"):
        to_vector_literal([0.5, 0.5])
    with pytest.raises(ValueError, match="NaN"):
        to_vector_literal([float("nan")] * EMBEDDING_DIMENSIONS)


def test_setup_refuses_a_table_with_another_vector_size(pool: ConnectionPool):
    with pool.connection() as conn:
        conn.execute("DROP TABLE IF EXISTS product_embeddings")
        conn.execute(
            "CREATE TABLE product_embeddings (sku text PRIMARY KEY, name text NOT NULL, "
            "model text NOT NULL, embedding vector(3) NOT NULL, updated_at timestamptz)"
        )
    try:
        with pytest.raises(StoreSetupError, match="vector\\(3\\)"):
            EmbeddingStore(pool).setup()
    finally:
        with pool.connection() as conn:  # leave a correct table for the other tests
            conn.execute("DROP TABLE product_embeddings")
        EmbeddingStore(pool).setup()
