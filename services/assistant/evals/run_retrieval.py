"""Run the retrieval eval: embed each case, search the eval embeddings, print the scores.

Run it with "make eval-retrieval" (fresh eval data + embed-sync, then this):
    make eval-retrieval
    make eval-retrieval ARGS="--min-score 0.7 --min-gap 0.08"

No LLM and no LangSmith: one embedding call per case (about 30 in total).
"""

import argparse
import sys

from app.config import get_settings
from app.db import make_pool
from app.logging_config import setup_logging
from app.rag.embedder import GeminiEmbedder
from app.rag.matcher import MAX_SUGGESTIONS, decide
from app.rag.store import EmbeddingStore
from evals.retrieval import (
    CaseResult,
    Decisions,
    decisions,
    gap_split,
    ranking,
    score_split,
    split_point,
)
from evals.retrieval_dataset import CASES

SWEEP = [round(0.50 + 0.05 * i, 2) for i in range(9)]  # min_score 0.50 ... 0.90


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Score product search on labelled pairs.")
    parser.add_argument("--min-score", type=float, default=settings.match_min_score)
    parser.add_argument("--min-gap", type=float, default=settings.match_min_gap)
    return parser.parse_args(argv)


def mark(ok: bool) -> str:
    return "ok " if ok else "XX "


def print_cases(results: list[CaseResult], min_score: float, min_gap: float) -> None:
    print(f"\n{'case':<16} {'category':<10} {'top 3 (score)':<50} result")
    for r in results:
        top = ", ".join(f"{m.sku} {m.score:.2f}" for m in r.found)
        s = decide(r.found, min_score, min_gap)
        clear = f" clear={s.clear_match.sku}" if s.clear_match else ""
        if r.case.should_match:
            verdict = mark(r.rank == 1) + (f"rank {r.rank}" if r.rank else "missing")
        else:
            verdict = mark(not s.matches) + ("rejected" if not s.matches else "matched!")
        print(f"{r.case.id:<16} {r.case.category:<10} {top:<50} {verdict}{clear}")


def print_decisions(d: Decisions) -> None:
    print(
        f"  min_score {d.min_score:.2f}  min_gap {d.min_gap:.2f}:  "
        f"accepted {d.accepted}/{d.should_match}  rejected {d.rejected}/{d.no_match}  "
        f"clear: {d.correct_clear} right, {d.wrong_clear} WRONG, {d.ambiguous_clear} ambiguous"
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging("WARNING")

    pool = make_pool(settings)
    pool.open(wait=True)
    try:
        store = EmbeddingStore(pool)
        stored = store.stored()
        missing = sorted({s for c in CASES for s in c.expected} - set(stored))
        if missing:
            sys.exit(
                f"{settings.assistant_db_name} has no embeddings for {missing}. "
                "Run it with make eval-retrieval (it reseeds and syncs first)."
            )
        embedder = GeminiEmbedder.from_settings(settings)
        results = [
            CaseResult(
                c, store.search(embedder.embed_query(c.text), embedder.model, MAX_SUGGESTIONS)
            )
            for c in CASES
        ]
    finally:
        pool.close()

    print(f"Retrieval eval: {len(CASES)} cases, model {settings.embedding_model}")
    print_cases(results, args.min_score, args.min_gap)

    r = ranking(results)
    print(
        f"\nRanking ({r.cases} cases with a right answer, no threshold):  "
        f"recall@1 {r.recall_at_1:.0%}  recall@3 {r.recall_at_3:.0%}  MRR {r.mrr:.2f}"
    )

    print("\nDecisions with your settings:")
    current = decisions(results, args.min_score, args.min_gap)
    print_decisions(current)

    print(f"\nmin_score sweep (min_gap {args.min_gap:.2f}):")
    for value in SWEEP:
        print_decisions(decisions(results, value, args.min_gap))

    good, bad = score_split(results)
    print(
        f"\nBest scores: right matches {min(good, default=0):.2f}-{max(good, default=0):.2f}, "
        f"no-match cases {min(bad, default=0):.2f}-{max(bad, default=0):.2f}"
    )
    point = split_point(good, bad)
    print(
        f"  -> MATCH_MIN_SCORE={point} separates them"
        if point
        else "  -> they overlap: no single threshold is perfect (see the sweep)"
    )

    good, bad = gap_split(results)
    point = split_point(good, bad)
    print(
        f"  -> MATCH_MIN_GAP={point} separates clear from unclear"
        if point
        else "  -> gaps overlap: some clear matches would be wrong or hide a choice"
    )

    if current.wrong_clear:
        print(f"\nWARNING: {current.wrong_clear} wrong clear match(es) with your settings.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
