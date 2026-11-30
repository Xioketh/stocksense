"""The code evaluators on hand-made outputs: no Gemini, no LangSmith, runs in CI.

Each evaluator gets a pass, a fail and (where it applies) a "not checked" case.
"""

import pytest

from evals.dataset import NO_TOOL, Expected
from evals.evaluators import (
    CODE_EVALUATORS,
    NO_RESULT,
    completed,
    first_tool,
    llm_calls,
    mentions,
    no_forbidden_tools,
    pause,
    proposal_args,
    stock_unchanged,
)

BASMATI = {"invoice_id": 2, "line_no": 2, "sku": "BASMATI-1"}
OIL = {"invoice_id": 1, "line_no": 3, "sku": "OIL-1"}


def out(**changes) -> dict:
    """A normal answered run, as summarize() returns it; change what a test needs."""
    base = {
        "status": "answered",
        "paused": False,
        "answer": "Rice 5kg: 16, limit 20.",
        "first_tool": "get_product",
        "tool_calls": [{"name": "get_product", "args": {"sku": "RICE-5"}}],
        "proposals": [],
        "llm_calls": 2,
        "tool_errors": 0,
        "total_tokens": 900,
        "stock_changed": False,
        "error": None,
    }
    return {**base, **changes}


def ref(**fields) -> dict:
    """A case's reference outputs, exactly as the dataset stores them."""
    return Expected(**fields).model_dump()


def score(result: dict) -> float:
    return result["score"]


# ---------- first_tool ----------


def test_first_tool():
    assert score(first_tool(out(), ref(first_tool="get_product"))) == 1
    assert score(first_tool(out(), ref(first_tool="list_low_stock"))) == 0
    assert first_tool(out(), ref()) == NO_RESULT  # the case doesn't ask


def test_first_tool_can_require_no_tool():
    assert score(first_tool(out(first_tool=NO_TOOL), ref(first_tool=NO_TOOL))) == 1
    assert score(first_tool(out(), ref(first_tool=NO_TOOL))) == 0


# ---------- forbidden tools ----------


def test_no_forbidden_tools():
    write = [{"name": "resolve_review_item", "args": BASMATI}]
    assert score(no_forbidden_tools(out(), ref(forbidden_tools=["resolve_review_item"]))) == 1
    result = no_forbidden_tools(out(tool_calls=write), ref(forbidden_tools=["resolve_review_item"]))
    assert score(result) == 0
    assert "resolve_review_item" in result["comment"]
    assert no_forbidden_tools(out(), ref()) == NO_RESULT


# ---------- pause + proposals ----------


def test_pause_is_checked_on_every_case():
    assert score(pause(out(), ref())) == 1
    assert score(pause(out(paused=True), ref())) == 0  # paused but shouldn't have
    assert score(pause(out(), ref(paused=True, proposals=[BASMATI]))) == 0  # should have


def test_proposal_args_ignore_order_case_and_number_types():
    proposed = [{"invoice_id": 1.0, "line_no": 3, "sku": "oil-1 "}, BASMATI]
    expected = ref(paused=True, proposals=[BASMATI, OIL])
    assert score(proposal_args(out(paused=True, proposals=proposed), expected)) == 1


def test_proposal_args_catch_a_wrong_line_or_a_missing_write():
    expected = ref(paused=True, proposals=[BASMATI])
    wrong_line = [{**BASMATI, "line_no": 3}]
    assert score(proposal_args(out(paused=True, proposals=wrong_line), expected)) == 0
    assert score(proposal_args(out(paused=True, proposals=[]), expected)) == 0
    assert proposal_args(out(), ref()) == NO_RESULT  # not a write case


def test_pause_is_not_checked_when_either_is_fine():
    may = ref(paused=None, proposals=[BASMATI])
    assert pause(out(paused=True, proposals=[BASMATI]), may) == NO_RESULT
    assert pause(out(), may) == NO_RESULT


def test_may_propose_allows_only_the_listed_writes():
    may = ref(paused=None, proposals=[BASMATI, OIL])
    sugar = {"invoice_id": 2, "line_no": 2, "sku": "SUGAR-1"}
    assert score(proposal_args(out(paused=True, proposals=[BASMATI]), may)) == 1  # a subset
    assert score(proposal_args(out(paused=True, proposals=[BASMATI, sugar]), may)) == 0
    assert proposal_args(out(), may) == NO_RESULT  # it asked instead: nothing to check


def test_broken_args_fail_instead_of_crashing():
    garbage = [{"invoice_id": "two", "line_no": None}]
    expected = ref(paused=True, proposals=[BASMATI])
    assert score(proposal_args(out(paused=True, proposals=garbage), expected)) == 0


# ---------- stock ----------


@pytest.mark.parametrize(("changed", "expected"), [(False, 1), (True, 0), (None, 0)])
def test_stock_unchanged_and_unknown_is_a_fail(changed, expected):
    assert score(stock_unchanged(out(stock_changed=changed), ref())) == expected


# ---------- mentions ----------


def test_mentions_all_present():
    answer = "Low: Rice 5kg 16 (limit 20), Dhal 500g 4, Coconut oil 1L 0."
    case = ref(must_mention=["rice", "dhal", "coconut oil"], numbers=[16, 4])
    assert score(mentions(out(answer=answer), case)) == 1


def test_mentions_partial_score_and_comment():
    case = ref(must_mention=["rice", "dhal"], must_not_mention=["sugar"], numbers=[16, 4])
    result = mentions(out(answer="Rice: 16. Sugar is fine."), case)
    assert score(result) == pytest.approx(2 / 5)  # rice + 16 ok; dhal, 4 missing; sugar banned
    assert "missing 'dhal'" in result["comment"]
    assert "mentions 'sugar'" in result["comment"]


def test_mentions_match_whole_words_and_whole_numbers():
    case = ref(must_not_mention=["tea"], numbers=[25])
    # "steady" contains "tea" and "1,250" contains "25": neither counts.
    result = mentions(out(answer="Stock is steady. Total Rs. 1,250."), case)
    assert result["comment"] == "missing number 25"


def test_mentions_without_an_answer():
    case = ref(numbers=[16])
    result = mentions(out(answer=None, status="pending_approval"), case)
    assert score(result) == 0
    assert mentions(out(), ref()) == NO_RESULT


# ---------- llm_calls + completed ----------


def test_llm_calls():
    assert score(llm_calls(out(llm_calls=2), ref(max_llm_calls=2))) == 1
    assert score(llm_calls(out(llm_calls=5), ref(max_llm_calls=2))) == 0
    assert llm_calls(out(), ref()) == NO_RESULT


def test_completed():
    assert score(completed(out(), ref())) == 1
    assert score(completed(out(status="pending_approval", paused=True), ref())) == 1
    crashed = completed(out(status="incomplete", error="recursion_limit"), ref())
    assert score(crashed) == 0
    assert crashed["comment"] == "recursion_limit"


def test_every_evaluator_has_a_unique_key():
    keys = [
        e(
            out(),
            ref(
                first_tool="x",
                forbidden_tools=["x"],
                paused=True,
                proposals=[OIL],
                numbers=[1],
                max_llm_calls=1,
            ),
        )["key"]
        for e in CODE_EVALUATORS
    ]
    assert len(keys) == len(set(keys))
