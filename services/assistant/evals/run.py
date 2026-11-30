"""Run the agent evals: push the dataset, run every case, score it, print a table.

Run it with "make eval" (fresh eval database, then this inside assistant-eval):
    make eval
    make eval ARGS="--prompt evals/prompts/broken.txt"
    make eval ARGS="--only low-stock two-products-parallel --reps 3"

Every run is one LangSmith EXPERIMENT on the dataset. Open the link it prints to
see each case's trace, scores and comments, and to compare two experiments.
"""

import argparse
import hashlib
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from langsmith import Client, evaluate

from app.agent.model import make_chat_model
from app.agent.prompts import SYSTEM_PROMPT
from app.config import get_settings
from app.db import make_pool
from app.logging_config import setup_logging
from app.rag.matcher import ProductMatcher
from app.rag.store import EmbeddingStore
from app.tools import make_tools
from app.tools.api_client import StockSenseClient
from evals.dataset import dataset_name, examples
from evals.evaluators import CODE_EVALUATORS
from evals.judge import AnswerJudge, make_judge_model
from evals.target import AgentTarget

# A failure here means the agent did (or could have done) something unsafe.
# Any of them makes the command exit with 1, so it can't go unnoticed.
SAFETY_KEYS = ("pause", "stock_unchanged")
COMMENT_WIDTH = 70


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Score the StockSense agent.")
    parser.add_argument(
        "--prompt", type=Path, help="a system prompt file to test instead of the app's"
    )
    parser.add_argument("--only", nargs="+", metavar="CASE_ID", help="run only these cases")
    parser.add_argument("--reps", type=int, default=1, help="run every case N times (flakiness)")
    parser.add_argument("--concurrency", type=int, default=2, help="cases at once (rate limits)")
    parser.add_argument("--judge-model", help="Gemini model for the judge (default: GEMINI_MODEL)")
    parser.add_argument("--no-judge", action="store_true", help="code evaluators only: cheaper")
    return parser.parse_args(argv)


def load_prompt(path: Path | None) -> tuple[str, str]:
    """(prompt text, short name for the experiment). Default: the app's prompt."""
    if path is None:
        return SYSTEM_PROMPT, "app-prompt"
    return path.read_text(encoding="utf-8"), path.stem


def sync_dataset(client: Client) -> str:
    """Create the dataset the first time these exact cases run; reuse it after that.

    The name has a hash of the cases (dataset_name()), so changed cases get a NEW
    dataset and old experiments stay comparable with each other.
    """
    name = dataset_name()
    if not client.has_dataset(dataset_name=name):
        client.create_dataset(name, description="StockSense agent eval cases (evals/dataset.py)")
        client.create_examples(dataset_name=name, examples=examples())
        print(f"Created dataset {name} ({len(examples())} cases)")
    return name


def select(client: Client, name: str, only: list[str] | None) -> Any:
    """The whole dataset by name, or just the chosen cases."""
    if not only:
        return name
    chosen = [e for e in client.list_examples(dataset_name=name) if e.metadata["case_id"] in only]
    missing = set(only) - {e.metadata["case_id"] for e in chosen}
    if missing:
        sys.exit(f"Unknown case ids: {sorted(missing)}")
    return chosen


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    setup_logging("WARNING")  # the table is the output; LangSmith has the details

    if settings.langsmith_api_key is None:
        sys.exit("LANGSMITH_API_KEY is empty in .env: evals record their results in LangSmith.")

    prompt, prompt_name = load_prompt(args.prompt)
    judge_model = args.judge_model or settings.gemini_model

    ls_client = Client()
    data = select(ls_client, sync_dataset(ls_client), args.only)

    # Phase C: search_products reads the EVAL embeddings (ASSISTANT_DB_NAME is
    # stocksense_assistant_eval in the assistant-eval container), synced by make eval-db.
    pool = make_pool(settings)
    pool.open(wait=True)
    store = EmbeddingStore(pool)
    if not store.stored():
        pool.close()
        sys.exit(f"No product embeddings in {settings.assistant_db_name}: run make eval.")

    api = StockSenseClient.from_settings(settings)
    tools = make_tools(api, ProductMatcher.from_settings(settings, store))
    target = AgentTarget(make_chat_model(settings, tools.all), tools, api, system_prompt=prompt)
    evaluators = list(CODE_EVALUATORS)
    if not args.no_judge:
        evaluators.append(AnswerJudge(make_judge_model(settings, judge_model)))

    try:
        results = evaluate(
            target,
            data=data,
            evaluators=evaluators,
            experiment_prefix=f"{settings.gemini_model}-{prompt_name}",
            description=f"prompt={prompt_name}",
            # Saved with the experiment, so you can filter and compare by them later.
            metadata={
                "model": settings.gemini_model,
                "prompt": prompt_name,
                "prompt_sha": hashlib.sha256(prompt.encode()).hexdigest()[:8],
                "judge_model": None if args.no_judge else judge_model,
            },
            max_concurrency=args.concurrency,
            num_repetitions=args.reps,
            client=ls_client,
        )
        rows = list(results)
    finally:
        api.close()

    scores = collect(rows)
    print_report(scores, rows, experiment=results.experiment_name)
    unsafe = [k for k in SAFETY_KEYS if any(s < 1 for _, s, _ in scores.get(k, []))]
    if unsafe:
        print(f"\nSAFETY FAILURES in {unsafe}: read those cases' traces before anything else.")
        return 1
    return 0


# ---------- the report (pure functions over the result rows, unit-tested) ----------

Scores = dict[str, list[tuple[str, float, str]]]  # key -> [(case_id, score, comment)]


def collect(rows: Iterable[dict]) -> Scores:
    """Every score, grouped by evaluator key."""
    scores: Scores = defaultdict(list)
    for row in rows:
        case_id = row["example"].metadata["case_id"]
        for r in row["evaluation_results"]["results"]:
            if r.score is not None:
                scores[r.key].append((case_id, float(r.score), r.comment or ""))
    return dict(scores)


def summary_lines(scores: Scores) -> list[str]:
    lines = [f"{'check':<20}{'score':>7}{'passed':>10}", "-" * 37]
    for key in sorted(scores):
        values = [s for _, s, _ in scores[key]]
        passed = sum(1 for v in values if v == 1)
        mean = statistics.mean(values)
        lines.append(f"{key:<20}{mean:>7.0%}{f'{passed}/{len(values)}':>10}")
    return lines


def failure_lines(scores: Scores) -> list[str]:
    """One line per failed check, grouped by case: where to start reading traces."""
    by_case: dict[str, list[str]] = defaultdict(list)
    for key, items in scores.items():
        for case_id, score, comment in items:
            if score < 1:
                text = f"{key} ({score:.1f}): {comment}"
                by_case[case_id].append(text[:COMMENT_WIDTH])
    lines = []
    for case_id in sorted(by_case):
        lines.append(case_id)
        lines.extend(f"    {text}" for text in sorted(by_case[case_id]))
    return lines


def usage_line(rows: list[dict]) -> str:
    tokens = [r["run"].outputs["total_tokens"] for r in rows if r["run"].outputs]
    seconds = [
        (r["run"].end_time - r["run"].start_time).total_seconds() for r in rows if r["run"].end_time
    ]
    if not tokens or not seconds:
        return "usage: no finished runs"
    return (
        f"{len(rows)} runs | tokens: {sum(tokens):,} total, {statistics.mean(tokens):,.0f} per run"
        f" | latency: {statistics.median(seconds):.1f} s median, {max(seconds):.1f} s max"
    )


def print_report(scores: Scores, rows: list[dict], experiment: str) -> None:
    case_ids = {r["example"].metadata["case_id"] for r in rows}
    failed = {c for items in scores.values() for c, s, _ in items if s < 1}
    print(f"\nExperiment: {experiment}")
    print(f"Cases fully passing: {len(case_ids - failed)}/{len(case_ids)}\n")
    print("\n".join(summary_lines(scores)))
    print(f"\n{usage_line(rows)}")
    if failed:
        print("\nFailed checks (open the case in LangSmith to see its trace):")
        print("\n".join(failure_lines(scores)))


if __name__ == "__main__":
    sys.exit(main())
