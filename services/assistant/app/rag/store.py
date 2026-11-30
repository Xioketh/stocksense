"""The product_embeddings table, in the assistant's OWN database.

It is a search COPY of product names, not the products themselves: the API still
owns products, stock and invoices. If this table is lost, "make embed-sync"
rebuilds it from the API. That's also why it needs no Alembic: setup() creates
it, the same way PostgresSaver.setup() creates the checkpoint tables.

Every query is fixed SQL with parameters. Nothing an LLM writes ever becomes SQL.
"""

import math
from dataclasses import dataclass

from psycopg_pool import ConnectionPool

from app.rag.embedder import EMBEDDING_DIMENSIONS

# Any fixed number works; it only has to differ from other advisory locks in this
# database (thread locks use hashtextextended(thread_id), a different number).
_SETUP_LOCK_KEY = 7_300_001

_SETUP_SQL = [
    # The image ships pgvector; CREATE EXTENSION turns it on in THIS database only.
    "CREATE EXTENSION IF NOT EXISTS vector",
    f"""
    CREATE TABLE IF NOT EXISTS product_embeddings (
        sku        text PRIMARY KEY,
        name       text NOT NULL,              -- the name that was embedded
        model      text NOT NULL,              -- the model that made the vector
        embedding  vector({EMBEDDING_DIMENSIONS}) NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    # HNSW = an approximate index for fast nearest-neighbour search on big tables.
    # vector_cosine_ops: built for the <=> (cosine distance) operator the search uses.
    # With a few hundred rows Postgres ignores it and scans the table (exact and fast).
    """
    CREATE INDEX IF NOT EXISTS product_embeddings_embedding_hnsw
    ON product_embeddings USING hnsw (embedding vector_cosine_ops)
    """,
]

# For a vector column, atttypmod holds its size: vector(768) -> 768.
_COLUMN_SIZE_SQL = """
    SELECT atttypmod AS size FROM pg_attribute
    WHERE attrelid = 'product_embeddings'::regclass AND attname = 'embedding'
"""

# <=> is cosine DISTANCE (0 = same direction). Score = 1 - distance, so higher = closer.
# ORDER BY uses the bare expression, so the HNSW index CAN be used on a big table.
_SEARCH_SQL = """
    SELECT sku, name, 1 - (embedding <=> %(query)s::vector) AS score
    FROM product_embeddings
    WHERE model = %(model)s
    ORDER BY embedding <=> %(query)s::vector
    LIMIT %(limit)s
"""

_UPSERT_SQL = """
    INSERT INTO product_embeddings (sku, name, model, embedding, updated_at)
    VALUES (%s, %s, %s, %s::vector, now())
    ON CONFLICT (sku) DO UPDATE
    SET name = EXCLUDED.name,
        model = EXCLUDED.model,
        embedding = EXCLUDED.embedding,
        updated_at = now()
"""


@dataclass(frozen=True)
class StoredProduct:
    sku: str
    name: str
    model: str


@dataclass(frozen=True)
class EmbeddingRow:
    sku: str
    name: str
    model: str
    embedding: list[float]


@dataclass(frozen=True)
class Match:
    sku: str
    name: str
    score: float


class StoreSetupError(Exception):
    """The table can't be used as it is (for example its vector size changed)."""


def to_vector_literal(values: list[float]) -> str:
    """pgvector's text form: '[0.1,0.2,...]'. Postgres casts it with ::vector.

    This is why we need no pgvector Python package. Checked here, because a
    wrong size or a NaN would only fail later, deep inside Postgres.
    """
    if len(values) != EMBEDDING_DIMENSIONS:
        raise ValueError(f"expected {EMBEDDING_DIMENSIONS} numbers, got {len(values)}")
    if not all(math.isfinite(v) for v in values):
        raise ValueError("a vector can't contain NaN or infinity")
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


class EmbeddingStore:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def setup(self) -> None:
        """Create the extension, table and index. Safe to run on every start.

        Two containers starting at the same moment could both run CREATE EXTENSION
        and one would fail on a duplicate. The advisory lock makes them take turns.
        It is a TRANSACTION lock (_xact_), so it is released at commit by itself.
        """
        with self._pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SETUP_LOCK_KEY,))
            for sql in _SETUP_SQL:
                conn.execute(sql)
            row = conn.execute(_COLUMN_SIZE_SQL).fetchone()
        # CREATE TABLE IF NOT EXISTS never changes an existing table, so check it.
        if row["size"] != EMBEDDING_DIMENSIONS:
            raise StoreSetupError(
                f"product_embeddings has vector({row['size']}) but the code uses "
                f"{EMBEDDING_DIMENSIONS}. Drop the table, restart, then run make embed-sync."
            )

    def stored(self) -> dict[str, StoredProduct]:
        """sku -> what is stored now. The sync compares this with the API's products."""
        with self._pool.connection() as conn:
            rows = conn.execute("SELECT sku, name, model FROM product_embeddings").fetchall()
        return {r["sku"]: StoredProduct(r["sku"], r["name"], r["model"]) for r in rows}

    def upsert(self, rows: list[EmbeddingRow]) -> None:
        """Insert or replace rows. All of them, or none (one transaction)."""
        if not rows:
            return
        params = [(r.sku, r.name, r.model, to_vector_literal(r.embedding)) for r in rows]
        with self._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.executemany(_UPSERT_SQL, params)

    def delete(self, skus: list[str]) -> int:
        """Remove products that no longer exist in the API. Returns how many were removed."""
        if not skus:
            return 0
        with self._pool.connection() as conn:
            cur = conn.execute("DELETE FROM product_embeddings WHERE sku = ANY(%s)", (skus,))
            return cur.rowcount

    def search(self, query: list[float], model: str, limit: int = 3) -> list[Match]:
        """The closest products to the query vector, best first.

        Only rows made by the SAME model are compared: vectors from two models
        live in different "spaces", so their distance means nothing.
        """
        params = {"query": to_vector_literal(query), "model": model, "limit": limit}
        with self._pool.connection() as conn:
            rows = conn.execute(_SEARCH_SQL, params).fetchall()
        return [Match(r["sku"], r["name"], round(float(r["score"]), 4)) for r in rows]
