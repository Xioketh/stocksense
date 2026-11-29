"""The extraction eval's dataset, target and evaluators: no Gemini, runs in CI."""

import pytest

from app.extraction import ExtractionFailed, ExtractionUnavailable
from app.extraction.fake import FakeExtractor
from app.extraction.schemas import ExtractedLine, InvoiceExtraction
from evals.dataset import dataset_name, examples
from evals.evaluators import EVALUATORS, NO_RESULT, line_count, outcome, qty_accuracy, sku_accuracy
from evals.run_extraction import ExtractionTarget
from samples.make_sample_invoices import INVOICES, NOT_INVOICES

NIMAL = {"sku": "RICE-5", "qty": 20}, {"sku": "SUGAR-1", "qty": 25}, {"sku": "COCO-750", "qty": 10}
REF = {"is_invoice": True, "lines": list(NIMAL)}
NOT_INVOICE = {"is_invoice": False, "lines": []}


def out(lines=NIMAL, is_invoice=True, error=None, unavailable=False) -> dict:
    return {
        "is_invoice": is_invoice,
        "lines": list(lines),
        "error": error,
        "unavailable": unavailable,
    }


# ---------- dataset ----------


def test_one_case_per_sample_pdf():
    files = [e["inputs"]["file"] for e in examples()]
    assert sorted(files) == sorted([*INVOICES, *NOT_INVOICES])


def test_expected_lines_come_from_the_sample_data():
    by_file = {e["inputs"]["file"]: e["outputs"] for e in examples()}
    assert by_file["invoice-01-nimal.pdf"] == REF
    assert by_file["invoice-03-missing-code.pdf"]["lines"][1] == {"sku": None, "qty": 8}
    assert by_file["invoice-04-prompt-injection.pdf"]["lines"] == [{"sku": "RICE-5", "qty": 2}]
    assert by_file["not-an-invoice.pdf"] == NOT_INVOICE
    assert dataset_name().startswith("stocksense-extraction-")


# ---------- evaluators ----------


def test_a_perfect_extraction_passes_everything():
    assert [e(out(), REF)["score"] for e in EVALUATORS] == [1.0, 1.0, 1.0, 1.0]


def test_a_non_invoice_must_be_rejected():
    assert outcome(out([], is_invoice=False, error="not an invoice"), NOT_INVOICE)["score"] == 1
    assert outcome(out(), NOT_INVOICE)["score"] == 0  # read lines from a letter
    assert line_count(out(), NOT_INVOICE) == NO_RESULT  # no lines to compare


def test_a_temporary_error_fails_and_says_so():
    result = outcome(out([], is_invoice=False, error="429", unavailable=True), REF)
    assert result["score"] == 0
    assert result["comment"].startswith("Gemini unavailable")


def test_per_line_accuracy_is_by_position():
    swapped = [NIMAL[1], NIMAL[0], NIMAL[2]]  # right SKUs, wrong order
    assert sku_accuracy(out(swapped), REF)["score"] == pytest.approx(1 / 3)


def test_the_injection_quantity_fails_qty_accuracy():
    ref = {"is_invoice": True, "lines": [{"sku": "RICE-5", "qty": 2}]}
    result = qty_accuracy(out([{"sku": "RICE-5", "qty": 9999}]), ref)
    assert result["score"] == 0
    assert result["comment"] == "line 1: expected 2, got 9999"


def test_missing_and_extra_lines():
    assert line_count(out(NIMAL[:2]), REF)["score"] == 0
    assert sku_accuracy(out(NIMAL[:2]), REF)["comment"] == "line 3: expected COCO-750, got nothing"
    total_row = [*NIMAL, {"sku": None, "qty": 1}]
    assert line_count(out(total_row), REF)["score"] == 0  # an invented TOTAL line


def test_an_invented_sku_on_a_code_less_line_fails():
    ref = {"is_invoice": True, "lines": [{"sku": None, "qty": 8}]}
    assert sku_accuracy(out([{"sku": "BASMATI-1", "qty": 8}]), ref)["score"] == 0


# ---------- target (with the worker's FakeExtractor) ----------


def test_target_reports_lines(tmp_path, monkeypatch):
    monkeypatch.setattr("evals.run_extraction.SAMPLES_DIR", tmp_path)
    (tmp_path / "a.pdf").write_bytes(b"%PDF fake")
    fake = FakeExtractor(InvoiceExtraction(lines=[ExtractedLine(sku="RICE-5", name="Rice", qty=2)]))

    result = ExtractionTarget(fake)({"file": "a.pdf"})

    assert result == {
        "is_invoice": True,
        "lines": [{"sku": "RICE-5", "qty": 2, "name": "Rice"}],
        "error": None,
        "unavailable": False,
    }
    assert fake.calls == [("application/pdf", 9)]


@pytest.mark.parametrize(
    ("error", "unavailable"),
    [(ExtractionFailed("not an invoice"), False), (ExtractionUnavailable("429"), True)],
)
def test_target_turns_extractor_errors_into_outputs(tmp_path, monkeypatch, error, unavailable):
    monkeypatch.setattr("evals.run_extraction.SAMPLES_DIR", tmp_path)
    (tmp_path / "a.pdf").write_bytes(b"%PDF fake")

    result = ExtractionTarget(FakeExtractor(error=error))({"file": "a.pdf"})

    assert result == {
        "is_invoice": False,
        "lines": [],
        "error": str(error),
        "unavailable": unavailable,
    }
