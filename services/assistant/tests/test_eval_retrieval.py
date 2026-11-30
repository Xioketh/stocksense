"""The retrieval eval's dataset and scoring: hand-made results, no Gemini, runs in CI."""

import re
from pathlib import Path

from app.rag.store import Match
from evals.retrieval import CaseResult, decisions, gap_split, ranking, split_point
from evals.retrieval_dataset import CASES, RetrievalCase

SEED = Path(__file__).parent.parent / "evals" / "seed.sql"


def seed_skus() -> set[str]:
    products = SEED.read_text(encoding="utf-8").split("INSERT INTO products")[1].split(";")[0]
    return set(re.findall(r"\(\d+, '([A-Z0-9-]+)'", products))


def result(expected: tuple[str, ...], *found: tuple[str, float]) -> CaseResult:
    case = RetrievalCase(id="t", category="wording", text="t", expected=expected)
    return CaseResult(case, [Match(sku, sku, score) for sku, score in found])


# ---------- the dataset ----------


def test_case_ids_are_unique():
    ids = [c.id for c in CASES]
    assert len(ids) == len(set(ids))


def test_every_expected_sku_is_a_seed_product():
    skus = seed_skus()
    assert len(skus) == 8  # if the seed changes, check these cases too
    for c in CASES:
        assert set(c.expected) <= skus, f"{c.id}: {set(c.expected) - skus} is not in seed.sql"


def test_the_dataset_covers_the_hard_cases():
    categories = {c.category for c in CASES}
    assert {"no_match", "injection", "ambiguous", "owner"} <= categories


# ---------- ranking ----------


def test_rank_and_gap():
    r = result(("DHAL-500",), ("RICE-5", 0.7), ("DHAL-500", 0.6))
    assert r.rank == 2
    assert round(r.gap, 2) == 0.1
    assert result(("DHAL-500",), ("RICE-5", 0.7)).rank is None


def test_recall_and_mrr():
    results = [
        result(("A",), ("A", 0.9), ("B", 0.5)),  # rank 1
        result(("A",), ("B", 0.9), ("A", 0.8)),  # rank 2
        result(("A",), ("B", 0.9), ("C", 0.8)),  # missing
        result((), ("B", 0.4)),  # no-match cases don't count for ranking
    ]
    r = ranking(results)
    assert r.cases == 3
    assert round(r.recall_at_1, 2) == 0.33
    assert round(r.recall_at_3, 2) == 0.67
    assert r.mrr == (1 + 0.5 + 0) / 3


# ---------- decisions ----------


def test_decisions_count_right_wrong_and_ambiguous_clear_matches():
    results = [
        result(("A",), ("A", 0.90), ("B", 0.60)),  # right and clear
        result((), ("C", 0.85), ("B", 0.50)),  # no-match case, but a clear match: WRONG
        result(("A", "B"), ("A", 0.90), ("B", 0.70)),  # clear on an ambiguous case
        result((), ("C", 0.40)),  # rejected correctly
    ]
    d = decisions(results, min_score=0.65, min_gap=0.10)
    assert (d.accepted, d.should_match) == (2, 2)
    assert (d.rejected, d.no_match) == (1, 2)
    assert (d.correct_clear, d.wrong_clear, d.ambiguous_clear) == (1, 1, 1)


def test_a_higher_threshold_rejects_more():
    results = [result((), ("C", 0.70)), result(("A",), ("A", 0.80))]
    assert decisions(results, 0.65, 0.05).rejected == 0
    assert decisions(results, 0.75, 0.05).rejected == 1


# ---------- choosing the settings ----------


def test_split_point_is_between_the_groups_or_none():
    assert split_point(good=[0.8, 0.9], bad=[0.5, 0.6]) == 0.7
    assert split_point(good=[0.6, 0.9], bad=[0.7]) is None  # they overlap
    assert split_point(good=[], bad=[0.5]) is None


def test_gap_split_puts_ambiguous_and_wrong_tops_on_the_bad_side():
    right = result(("A",), ("A", 0.9), ("B", 0.6))
    ambiguous = result(("A", "B"), ("A", 0.8), ("B", 0.78))
    wrong_top = result(("A",), ("B", 0.8), ("A", 0.7))
    good, bad = gap_split([right, ambiguous, wrong_top])
    assert [round(g, 2) for g in good] == [0.3]
    assert [round(b, 2) for b in bad] == [0.02, 0.1]
