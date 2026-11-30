"""Scoring for the retrieval eval: pure functions, no Gemini, no database (tested in CI).

Two kinds of numbers:
- RANKING (no threshold): is the right product in the top 3, and how high?
    recall@1, recall@3, MRR (mean reciprocal rank: 1st = 1, 2nd = 0.5, 3rd = 0.33, missing = 0)
- DECISIONS (with min_score and min_gap, the same decide() the tool uses):
    accepted   right product shown first and above the threshold
    rejected   a no-match case where nothing passed the threshold
    wrong_clear  a clear_match on the WRONG product: the agent would propose it (D1).
                 The owner still approves, but this is the number to keep at 0.
"""

from dataclasses import dataclass

from app.rag.matcher import decide
from app.rag.store import Match
from evals.retrieval_dataset import RetrievalCase


@dataclass(frozen=True)
class CaseResult:
    case: RetrievalCase
    found: list[Match]  # the top results BEFORE any threshold, best first

    @property
    def rank(self) -> int | None:
        """1-based position of the first correct product, or None if it isn't there."""
        for i, m in enumerate(self.found, start=1):
            if m.sku in self.case.expected:
                return i
        return None

    @property
    def best_score(self) -> float:
        return self.found[0].score if self.found else 0.0

    @property
    def gap(self) -> float:
        """How far the best is ahead of the runner-up (1.0 when there is no runner-up)."""
        return self.found[0].score - self.found[1].score if len(self.found) > 1 else 1.0


@dataclass(frozen=True)
class Ranking:
    cases: int
    recall_at_1: float
    recall_at_3: float
    mrr: float


@dataclass(frozen=True)
class Decisions:
    min_score: float
    min_gap: float
    accepted: int
    should_match: int
    rejected: int
    no_match: int
    correct_clear: int
    wrong_clear: int
    ambiguous_clear: int  # a clear match where the owner should have been asked


def ranking(results: list[CaseResult]) -> Ranking:
    scored = [r for r in results if r.case.should_match]
    if not scored:
        return Ranking(0, 0.0, 0.0, 0.0)
    n = len(scored)
    return Ranking(
        cases=n,
        recall_at_1=sum(r.rank == 1 for r in scored) / n,
        recall_at_3=sum(r.rank is not None for r in scored) / n,
        mrr=sum(1 / r.rank for r in scored if r.rank) / n,
    )


def decisions(results: list[CaseResult], min_score: float, min_gap: float) -> Decisions:
    accepted = rejected = correct_clear = wrong_clear = ambiguous_clear = 0
    for r in results:
        s = decide(r.found, min_score, min_gap)
        if r.case.should_match:
            accepted += bool(s.matches) and s.matches[0].sku in r.case.expected
        else:
            rejected += not s.matches
        if s.clear_match is None:
            continue
        if s.clear_match.sku not in r.case.expected:
            wrong_clear += 1
        elif r.case.ambiguous:
            ambiguous_clear += 1
        else:
            correct_clear += 1
    return Decisions(
        min_score=min_score,
        min_gap=min_gap,
        accepted=accepted,
        should_match=sum(r.case.should_match for r in results),
        rejected=rejected,
        no_match=sum(not r.case.should_match for r in results),
        correct_clear=correct_clear,
        wrong_clear=wrong_clear,
        ambiguous_clear=ambiguous_clear,
    )


def split_point(good: list[float], bad: list[float]) -> float | None:
    """A value between the two groups if every good one is above every bad one, else None.

    For min_score: good = best scores of right matches, bad = best scores of no-match cases.
    For min_gap:   good = gaps of right, unambiguous matches, bad = gaps where a clear
                   match would be wrong or hide a real choice.
    """
    if not good or not bad or min(good) <= max(bad):
        return None
    return round((min(good) + max(bad)) / 2, 2)


def score_split(results: list[CaseResult]) -> tuple[list[float], list[float]]:
    good = [r.best_score for r in results if r.case.should_match and r.rank == 1]
    bad = [r.best_score for r in results if not r.case.should_match]
    return good, bad


def gap_split(results: list[CaseResult]) -> tuple[list[float], list[float]]:
    good = [r.gap for r in results if r.rank == 1 and not r.case.ambiguous]
    bad = [
        r.gap
        for r in results
        if r.found and (r.case.ambiguous or r.found[0].sku not in r.case.expected)
    ]
    return good, bad
