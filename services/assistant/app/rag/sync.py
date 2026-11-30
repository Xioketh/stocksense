"""Copy product names from the API into product_embeddings (make embed-sync).

Run INSIDE the assistant container, so the API is at http://api:8080:
    docker compose exec assistant python -m app.rag.sync
    docker compose exec assistant python -m app.rag.sync --full   (re-embed everything)

Only new, renamed or other-model products are embedded, so a second run with no
product changes costs nothing. Products that no longer exist are removed.

Products are read through the API (never from the API's tables), like every tool.
"""

import argparse
import logging
from dataclasses import dataclass

from app.config import get_settings
from app.db import make_pool
from app.logging_config import setup_logging
from app.rag.embedder import Embedder, GeminiEmbedder
from app.rag.store import EmbeddingRow, EmbeddingStore
from app.tools.api_client import StockSenseClient

logger = logging.getLogger(__name__)

PAGE_SIZE = 200  # the API's maximum limit for GET /products
# Embed and save in chunks: if Gemini fails half-way, the finished chunks are kept
# and the next run only does the rest.
CHUNK_SIZE = 100


class SyncError(Exception):
    """The sync stopped on purpose, before changing anything it shouldn't."""


@dataclass(frozen=True)
class Product:
    sku: str
    name: str


@dataclass(frozen=True)
class SyncResult:
    products: int  # products in the API
    embedded: int  # new, renamed, or made by another model
    deleted: int  # stored, but no longer in the API
    unchanged: int


def fetch_products(client: StockSenseClient) -> list[Product]:
    """Every product, page by page (one request returns at most PAGE_SIZE)."""
    products: list[Product] = []
    offset = 0
    while True:
        page = client.get("/products", params={"limit": PAGE_SIZE, "offset": offset})
        products.extend(Product(p["sku"], p["name"]) for p in page["items"])
        offset += PAGE_SIZE
        if not page["items"] or offset >= page["total"]:
            return products


def sync_products(
    client: StockSenseClient, store: EmbeddingStore, embedder: Embedder, full: bool = False
) -> SyncResult:
    products = fetch_products(client)
    stored = store.stored()

    # An empty answer is far more likely a wrong API URL or database than a shop
    # with no products. Deleting every embedding then would break all suggestions.
    if not products and stored:
        raise SyncError(
            f"The API returned no products but {len(stored)} are stored. "
            "Check STOCKSENSE_API_URL; nothing was changed."
        )

    def needs_embedding(p: Product) -> bool:
        old = stored.get(p.sku)
        return full or old is None or old.name != p.name or old.model != embedder.model

    todo = [p for p in products if needs_embedding(p)]
    for start in range(0, len(todo), CHUNK_SIZE):
        chunk = todo[start : start + CHUNK_SIZE]
        vectors = embedder.embed_documents([p.name for p in chunk])
        store.upsert(
            [
                EmbeddingRow(sku=p.sku, name=p.name, model=embedder.model, embedding=v)
                for p, v in zip(chunk, vectors, strict=True)
            ]
        )

    gone = sorted(set(stored) - {p.sku for p in products})
    deleted = store.delete(gone)

    result = SyncResult(
        products=len(products),
        embedded=len(todo),
        deleted=deleted,
        unchanged=len(products) - len(todo),
    )
    logger.info("embed sync finished", extra={"model": embedder.model, **result.__dict__})
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Embed StockSense product names.")
    parser.add_argument(
        "--full",
        action="store_true",
        help="re-embed every product (after changing the text format in embedder.py)",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_level)

    pool = make_pool(settings)
    pool.open(wait=True)
    client = StockSenseClient.from_settings(settings)
    try:
        store = EmbeddingStore(pool)
        store.setup()  # the sync can run before the assistant has ever started
        result = sync_products(client, store, GeminiEmbedder.from_settings(settings), args.full)
    finally:
        client.close()
        pool.close()

    print(
        f"{result.products} products: {result.embedded} embedded, "
        f"{result.unchanged} unchanged, {result.deleted} deleted "
        f"(model {settings.embedding_model})"
    )


if __name__ == "__main__":
    main()
