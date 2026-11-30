"""search_products: a READ tool that turns words into SKUs (Phase C).

It is the only tool that does not call the StockSense API: it searches the
assistant's own product_embeddings table. It returns names and SKUs only,
never stock, so the agent still reads quantities through the API.
"""

import json
import logging

import psycopg
from langchain_core.tools import BaseTool, tool

from app.rag.embedder import EmbeddingError
from app.rag.matcher import ProductSearch, Suggestions
from app.tools.api_client import ApiError

logger = logging.getLogger(__name__)

# What the LLM should do next, in the tool result itself (Lesson 4: design for the agent).
NOTE_CLEAR = (
    "One product is clearly closest. Matching is by name only: check stock with get_product."
)
NOTE_UNCLEAR = "Several products are close. Ask the owner which one; don't pick one yourself."
NOTE_NONE = "No product is similar enough. Tell the owner; you can't create products."


def suggestions_json(s: Suggestions) -> str:
    matches = [{"sku": m.sku, "name": m.name, "score": m.score} for m in s.matches]
    if s.clear_match:
        note = NOTE_CLEAR
    elif matches:
        note = NOTE_UNCLEAR
    else:
        note = NOTE_NONE
    return json.dumps(
        {
            "matches": matches,
            "clear_match": s.clear_match.sku if s.clear_match else None,
            "note": note,
        }
    )


def make_search_tool(matcher: ProductSearch) -> BaseTool:
    @tool
    def search_products(text: str) -> str:
        """Find existing products by name or description, most similar first (at most 3).

        Use it to turn words into a SKU: a product the owner names without its SKU
        ("rice", "the coconut oil"), or an invoice line with no SKU or an unknown one
        (pass the product words from its raw_name, for example "Red dhal 500g").
        Each match has a similarity score from 0 to 1. clear_match is a SKU only when
        one product is clearly the best; otherwise it is null.
        """
        if not text.strip():
            return ApiError("invalid_request", None, "Give some product words to search.").to_json()
        try:
            return suggestions_json(matcher.suggest(text))
        except EmbeddingError as exc:
            return ApiError("search_unavailable", None, str(exc)).to_json()
        except psycopg.Error:
            logger.exception("product search failed")
            return ApiError(
                "search_unavailable", None, "Product search is unavailable right now."
            ).to_json()

    return search_products
