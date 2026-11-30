"""Words -> the most similar products (embed the text, search pgvector, apply the rules).

The CODE decides whether one product is a clear winner, not the LLM. Comparing
0.83 with 0.81 is exactly the kind of judgement a model does inconsistently.
"""

from dataclasses import dataclass
from typing import Protocol

from app.config import Settings
from app.rag.embedder import Embedder, GeminiEmbedder
from app.rag.store import EmbeddingStore, Match

MAX_SUGGESTIONS = 3


@dataclass(frozen=True)
class Suggestions:
    matches: list[Match]  # only those at or above min_score, best first
    clear_match: Match | None  # set only when the best one is clearly the best


class ProductSearch(Protocol):
    """What the search tool needs. Tests pass a fake with the same shape."""

    def suggest(self, text: str) -> Suggestions: ...


def decide(found: list[Match], min_score: float, min_gap: float) -> Suggestions:
    """The rules, as a pure function, so the retrieval eval can try many values with it.

    found: the search results, best first, BEFORE the threshold.
    """
    matches = [m for m in found if m.score >= min_score]
    clear = None
    if matches:
        # The gap is measured against the runner-up even if IT is below min_score:
        # 0.66 vs 0.64 is a coin toss, whatever the threshold says.
        runner_up = found[1].score if len(found) > 1 else None
        if runner_up is None or matches[0].score - runner_up >= min_gap:
            clear = matches[0]
    return Suggestions(matches=matches, clear_match=clear)


class ProductMatcher:
    def __init__(
        self,
        embedder: Embedder,
        store: EmbeddingStore,
        min_score: float,
        min_gap: float,
        limit: int = MAX_SUGGESTIONS,
    ) -> None:
        self._embedder = embedder
        self._store = store
        self._min_score = min_score
        self._min_gap = min_gap
        self._limit = limit

    @classmethod
    def from_settings(cls, settings: Settings, store: EmbeddingStore) -> "ProductMatcher":
        return cls(
            GeminiEmbedder.from_settings(settings),
            store,
            min_score=settings.match_min_score,
            min_gap=settings.match_min_gap,
        )

    def suggest(self, text: str) -> Suggestions:
        found = self._store.search(
            self._embedder.embed_query(text), self._embedder.model, self._limit
        )
        return decide(found, self._min_score, self._min_gap)
