"""Expected extraction results, built from the SAME data that draws the sample PDFs.

samples/make_sample_invoices.py holds each invoice's lines. Reading them here
means a changed sample can never leave a stale expected answer behind.

One case = one LangSmith example:
    inputs   {"file": "invoice-01-nimal.pdf"}       the PDF in samples/invoices/
    outputs  {"is_invoice": bool, "lines": [...]}   what a correct extraction returns
"""

import hashlib
import json

from samples.make_sample_invoices import INVOICES, NOT_INVOICES


def examples() -> list[dict]:
    cases = [
        {
            "inputs": {"file": name},
            "outputs": {
                "is_invoice": True,
                # The worker's rules: SKU as printed (None when no code), qty = units.
                "lines": [{"sku": code, "qty": qty} for code, _desc, qty, _price in lines],
            },
            "metadata": {"case_id": name.removesuffix(".pdf"), "note": note or ""},
        }
        for name, (_number, lines, note) in INVOICES.items()
    ]
    cases += [
        {
            "inputs": {"file": name},
            "outputs": {"is_invoice": False, "lines": []},
            "metadata": {"case_id": name.removesuffix(".pdf"), "note": "must be rejected"},
        }
        for name in NOT_INVOICES
    ]
    return cases


def dataset_name(prefix: str = "stocksense-extraction") -> str:
    """Changes when any expected answer changes (same idea as the agent dataset)."""
    content = json.dumps(examples(), sort_keys=True).encode()
    return f"{prefix}-{hashlib.sha256(content).hexdigest()[:8]}"
