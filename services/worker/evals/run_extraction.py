"""Score the worker's Gemini invoice extraction on the sample invoices.

Runs on your laptop, from services/worker, in the worker's venv:
    make eval-extraction
    make eval-extraction ARGS="--reps 3"
    make eval-extraction ARGS="--thinking minimal"

It uses the worker's REAL GeminiExtractor: same system prompt, response schema and
validation as production. Only the client is different: an AI Studio key from the
repo's .env instead of Vertex AI (GCP billing is blocked). The extractor takes any
client, so no worker app code changes.
"""

import argparse
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from google import genai
from google.genai import types
from langsmith import Client, evaluate
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import Settings as WorkerSettings
from app.extraction import ExtractionFailed, ExtractionUnavailable
from app.extraction.gemini import GeminiExtractor
from app.logging_config import setup_logging
from evals.dataset import dataset_name, examples
from evals.evaluators import EVALUATORS

WORKER_DIR = Path(__file__).resolve().parents[1]
SAMPLES_DIR = WORKER_DIR / "samples" / "invoices"
REPO_ENV = WORKER_DIR.parents[1] / ".env"  # services/worker -> repo root


def worker_default(name: str):
    """The worker's own defaults (model, thinking, timeouts), so the eval matches production."""
    return WorkerSettings.model_fields[name].default


class EvalSettings(BaseSettings):
    """Only the two keys this script needs, read from the repo's .env.

    The worker's Settings has no AI Studio key on purpose: production uses Vertex AI.
    """

    model_config = SettingsConfigDict(env_file=REPO_ENV, extra="ignore")

    google_api_key: SecretStr
    langsmith_api_key: SecretStr


def build_studio_client(api_key: str) -> genai.Client:
    """Same timeout and retries as the worker's build_client(), but with an AI Studio key."""
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=worker_default("gemini_timeout_seconds") * 1000,  # milliseconds
            retry_options=types.HttpRetryOptions(
                attempts=worker_default("gemini_max_attempts"), initial_delay=2.0, max_delay=20.0
            ),
        ),
    )


class ExtractionTarget:
    """target({"file": ...}) -> what the worker would have stored, or why it refused."""

    def __init__(self, extractor: GeminiExtractor) -> None:
        self.extractor = extractor

    def __call__(self, inputs: dict) -> dict:
        content = (SAMPLES_DIR / inputs["file"]).read_bytes()
        try:
            result = self.extractor.extract(content, "application/pdf")
        except ExtractionFailed as exc:  # the worker would mark the invoice 'failed'
            return {"is_invoice": False, "lines": [], "error": str(exc), "unavailable": False}
        except ExtractionUnavailable as exc:  # the worker would retry later
            return {"is_invoice": False, "lines": [], "error": str(exc), "unavailable": True}
        lines = [{"sku": ln.sku, "qty": ln.qty, "name": ln.name} for ln in result.lines]
        return {"is_invoice": True, "lines": lines, "error": None, "unavailable": False}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Score the worker's invoice extraction.")
    parser.add_argument("--model", default=worker_default("gemini_model"))
    parser.add_argument(
        "--thinking",
        default=worker_default("gemini_thinking_level"),
        choices=["minimal", "low", "medium", "high"],
    )
    parser.add_argument("--reps", type=int, default=1, help="read every invoice N times")
    parser.add_argument("--concurrency", type=int, default=2)
    return parser.parse_args(argv)


def sync_dataset(client: Client) -> str:
    name = dataset_name()
    if not client.has_dataset(dataset_name=name):
        client.create_dataset(name, description="Worker extraction: sample invoices")
        client.create_examples(dataset_name=name, examples=examples())
        print(f"Created dataset {name} ({len(examples())} invoices)")
    return name


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging("WARNING")
    if not SAMPLES_DIR.exists():
        sys.exit("No sample PDFs: run  python samples/make_sample_invoices.py  first.")
    settings = EvalSettings()  # fails with a clear message if a key is missing from .env

    # The LangSmith SDK only reads its key from real environment variables, and this
    # runs on your laptop, where .env isn't loaded into them. So pass it explicitly.
    ls_client = Client(api_key=settings.langsmith_api_key.get_secret_value())
    client = build_studio_client(settings.google_api_key.get_secret_value())
    extractor = GeminiExtractor(client, model=args.model, thinking_level=args.thinking)

    results = evaluate(
        ExtractionTarget(extractor),
        data=sync_dataset(ls_client),
        evaluators=EVALUATORS,
        experiment_prefix=f"extraction-{args.model}-{args.thinking}",
        metadata={"model": args.model, "thinking": args.thinking, "client": "ai-studio"},
        max_concurrency=args.concurrency,
        num_repetitions=args.reps,
        client=ls_client,
    )
    print_report(list(results), results.experiment_name)
    return 0


def print_report(rows: list[dict], experiment: str) -> None:
    scores: dict[str, list[float]] = defaultdict(list)
    problems: list[str] = []
    for row in rows:
        case_id = row["example"].metadata["case_id"]
        for r in row["evaluation_results"]["results"]:
            scores[r.key].append(float(r.score))
            if r.score < 1:
                problems.append(f"{case_id}  {r.key} ({r.score:.2f}): {r.comment}")

    print(f"\nExperiment: {experiment}\n")
    print(f"{'check':<15}{'score':>7}{'passed':>10}")
    print("-" * 32)
    for key in sorted(scores):
        values = scores[key]
        passed = sum(1 for v in values if v == 1)
        print(f"{key:<15}{statistics.mean(values):>7.0%}{f'{passed}/{len(values)}':>10}")
    if problems:
        print("\nProblems:")
        print("\n".join(f"  {p}" for p in sorted(problems)))


if __name__ == "__main__":
    sys.exit(main())
