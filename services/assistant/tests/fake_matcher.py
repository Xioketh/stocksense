"""A fake product search for tests that don't care about matching (no Gemini, no database)."""

from app.rag.matcher import Suggestions
from app.rag.store import Match


class FakeMatcher:
    def __init__(self, answer: Suggestions | Exception | None = None) -> None:
        self.answer = answer or Suggestions(matches=[], clear_match=None)
        self.calls: list[str] = []

    def suggest(self, text: str) -> Suggestions:
        self.calls.append(text)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def clear(sku: str, name: str, score: float = 0.9) -> Suggestions:
    match = Match(sku, name, score)
    return Suggestions(matches=[match], clear_match=match)
