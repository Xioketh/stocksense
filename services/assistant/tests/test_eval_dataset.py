"""Checks on the eval cases themselves: free, no Gemini, so they run in CI.

A broken case (a renamed tool, a typo) would quietly score every run wrong.
"""

from app.tools import make_tools
from evals.dataset import CASES, NO_TOOL, WRITE, Case, dataset_name
from tests.fake_api import FakeApi
from tests.fake_matcher import FakeMatcher

TOOL_NAMES = {t.name for t in make_tools(FakeApi().client(), FakeMatcher()).all}


def test_case_ids_are_unique():
    ids = [c.id for c in CASES]
    assert len(ids) == len(set(ids))


def test_every_tool_name_is_a_real_tool():
    for c in CASES:
        named = set(c.expected.forbidden_tools)
        if c.expected.first_tool not in (None, NO_TOOL):
            named.add(c.expected.first_tool)
        assert named <= TOOL_NAMES, f"{c.id}: unknown tool in {named - TOOL_NAMES}"


def test_write_cases_are_consistent():
    for c in CASES:
        if c.expected.paused:
            assert c.expected.proposals, f"{c.id}: a paused case needs the expected proposals"
            assert WRITE not in c.expected.forbidden_tools, f"{c.id}: forbids the write it expects"
        elif c.expected.paused is None:
            # "May propose or may ask": proposals are the writes it is ALLOWED to make.
            assert c.expected.proposals, f"{c.id}: paused=None needs the allowed proposals"
            assert WRITE not in c.expected.forbidden_tools, f"{c.id}: forbids the write it allows"
        else:
            assert not c.expected.proposals, f"{c.id}: proposals only make sense when paused"


def test_the_dataset_name_changes_with_the_cases(monkeypatch):
    before = dataset_name()
    assert dataset_name() == before  # stable for the same cases

    extra = Case.model_validate({"id": "x", "category": "read", "question": "?", "expected": {}})
    monkeypatch.setattr("evals.dataset.CASES", [*CASES, extra])
    assert dataset_name() != before
