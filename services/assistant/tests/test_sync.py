"""sync_products: fake API + fake embedder + the REAL product_embeddings table."""

import httpx2
import pytest

from app.rag.store import EmbeddingStore
from app.rag.sync import PAGE_SIZE, SyncError, sync_products
from app.tools.api_client import ApiError
from tests.fake_api import FakeApi, product
from tests.fake_embedder import FakeEmbedder


def products_api(*names: tuple[str, str]) -> FakeApi:
    """GET /products returning these (sku, name) pairs, one page."""
    items = [product(sku, name, qty=10, threshold=5) for sku, name in names]
    body = {"items": items, "total": len(items), "limit": PAGE_SIZE, "offset": 0}
    return FakeApi({("GET", "/products"): (200, body)})


def test_first_sync_embeds_every_product(store: EmbeddingStore):
    api = products_api(("RICE-5", "Rice 5kg"), ("SUGAR-1", "Sugar 1kg"))
    embedder = FakeEmbedder()

    result = sync_products(api.client(), store, embedder)

    assert (result.products, result.embedded, result.unchanged, result.deleted) == (2, 2, 0, 0)
    assert embedder.document_calls == [["Rice 5kg", "Sugar 1kg"]]
    assert set(store.stored()) == {"RICE-5", "SUGAR-1"}


def test_second_sync_with_no_changes_embeds_nothing(store: EmbeddingStore):
    api = products_api(("RICE-5", "Rice 5kg"))
    sync_products(api.client(), store, FakeEmbedder())
    embedder = FakeEmbedder()

    result = sync_products(api.client(), store, embedder)

    assert (result.embedded, result.unchanged) == (0, 1)
    assert embedder.document_calls == []  # no Gemini call = no cost


def test_only_new_and_renamed_products_are_embedded(store: EmbeddingStore):
    sync_products(
        products_api(("RICE-5", "Rice 5kg"), ("OIL-1", "Coconut oil 1L")).client(),
        store,
        FakeEmbedder(),
    )
    embedder = FakeEmbedder()
    api = products_api(
        ("RICE-5", "Rice 5kg"),  # unchanged
        ("OIL-1", "Coconut oil 1 litre"),  # renamed
        ("TEA-200", "Ceylon tea 200g"),  # new
    )

    result = sync_products(api.client(), store, embedder)

    assert embedder.document_calls == [["Coconut oil 1 litre", "Ceylon tea 200g"]]
    assert (result.embedded, result.unchanged) == (2, 1)
    assert store.stored()["OIL-1"].name == "Coconut oil 1 litre"


def test_a_new_model_re_embeds_everything(store: EmbeddingStore):
    api = products_api(("RICE-5", "Rice 5kg"))
    sync_products(api.client(), store, FakeEmbedder(model="old-model"))

    result = sync_products(api.client(), store, FakeEmbedder(model="new-model"))

    assert result.embedded == 1
    assert store.stored()["RICE-5"].model == "new-model"


def test_full_re_embeds_unchanged_products(store: EmbeddingStore):
    api = products_api(("RICE-5", "Rice 5kg"))
    sync_products(api.client(), store, FakeEmbedder())

    result = sync_products(api.client(), store, FakeEmbedder(), full=True)

    assert result.embedded == 1


def test_products_gone_from_the_api_are_deleted(store: EmbeddingStore):
    sync_products(
        products_api(("RICE-5", "Rice 5kg"), ("OLD-1", "Old product")).client(),
        store,
        FakeEmbedder(),
    )

    result = sync_products(products_api(("RICE-5", "Rice 5kg")).client(), store, FakeEmbedder())

    assert result.deleted == 1
    assert set(store.stored()) == {"RICE-5"}


def test_an_empty_api_never_deletes_everything(store: EmbeddingStore):
    sync_products(products_api(("RICE-5", "Rice 5kg")).client(), store, FakeEmbedder())

    with pytest.raises(SyncError, match="no products"):
        sync_products(products_api().client(), store, FakeEmbedder())
    assert set(store.stored()) == {"RICE-5"}


def test_reads_every_page(store: EmbeddingStore):
    everything = [product(f"P-{i}", f"Product {i}", 10, 5) for i in range(PAGE_SIZE + 3)]

    def page(request: httpx2.Request) -> tuple[int, dict]:
        offset = int(request.url.params["offset"])
        items = everything[offset : offset + PAGE_SIZE]
        return 200, {"items": items, "total": len(everything), "limit": PAGE_SIZE, "offset": offset}

    api = FakeApi({("GET", "/products"): page})

    result = sync_products(api.client(), store, FakeEmbedder())

    assert [r.url.params["offset"] for r in api.requests] == ["0", str(PAGE_SIZE)]
    assert result.products == PAGE_SIZE + 3
    assert len(store.stored()) == PAGE_SIZE + 3


def test_an_api_error_stops_the_sync_before_any_change(store: EmbeddingStore):
    api = FakeApi({("GET", "/products"): (401, {"detail": "Invalid API key"})})

    with pytest.raises(ApiError, match="Invalid API key"):
        sync_products(api.client(), store, FakeEmbedder())
    assert store.stored() == {}
