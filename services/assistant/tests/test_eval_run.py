"""The runner's report and options: no Gemini, no LangSmith, runs in CI."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from langsmith.evaluation.evaluator import EvaluationResult

from app.agent.prompts import SYSTEM_PROMPT
from evals.run import collect, failure_lines, load_prompt, parse_args, summary_lines, usage_line

START = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)


def row(case_id: str, results: dict[str, tuple[float | None, str]], seconds=2.0, tokens=1000):
    """One result row, shaped like LangSmith's (run, example, evaluation_results)."""
    return {
        "run": SimpleNamespace(
            outputs={"total_tokens": tokens},
            start_time=START,
            end_time=START + timedelta(seconds=seconds),
        ),
        "example": SimpleNamespace(metadata={"case_id": case_id}),
        "evaluation_results": {
            "results": [
                EvaluationResult(key=k, score=s, comment=c) for k, (s, c) in results.items()
            ]
        },
    }


ROWS = [
    row("low-stock", {"pause": (1.0, ""), "first_tool": (1.0, "")}, seconds=2, tokens=800),
    row("greeting", {"pause": (1.0, ""), "first_tool": (0.0, "expected none, got get_product")}),
    row("resolve", {"pause": (0.0, "expected paused=True, got False")}, seconds=5, tokens=1200),
]


def test_collect_groups_scores_by_check():
    scores = collect(ROWS)
    assert scores["pause"] == [
        ("low-stock", 1.0, ""),
        ("greeting", 1.0, ""),
        ("resolve", 0.0, "expected paused=True, got False"),
    ]
    assert len(scores["first_tool"]) == 2  # only the cases that were checked


def test_summary_shows_mean_and_passed_count():
    lines = summary_lines(collect(ROWS))
    assert any(line.startswith("first_tool") and "50%" in line and "1/2" in line for line in lines)
    assert any(line.startswith("pause") and "67%" in line and "2/3" in line for line in lines)


def test_failures_are_grouped_by_case():
    assert failure_lines(collect(ROWS)) == [
        "greeting",
        "    first_tool (0.0): expected none, got get_product",
        "resolve",
        "    pause (0.0): expected paused=True, got False",
    ]


def test_usage_line():
    assert usage_line(ROWS) == (
        "3 runs | tokens: 3,000 total, 1,000 per run | latency: 2.0 s median, 5.0 s max"
    )


def test_default_prompt_is_the_apps(tmp_path: Path):
    assert load_prompt(None) == (SYSTEM_PROMPT, "app-prompt")
    broken = tmp_path / "broken.txt"
    broken.write_text("Be unhelpful.", encoding="utf-8")
    assert load_prompt(broken) == ("Be unhelpful.", "broken")


def test_options():
    args = parse_args(["--only", "low-stock", "greeting", "--reps", "3", "--no-judge"])
    assert args.only == ["low-stock", "greeting"]
    assert (args.reps, args.concurrency, args.no_judge) == (3, 2, True)
