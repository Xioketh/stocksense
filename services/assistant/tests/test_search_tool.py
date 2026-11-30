"""The search_products tool: compact JSON, notes for the LLM, one error shape."""

import json

import psycopg

from app.rag.embedder import EmbeddingError
from app.rag.matcher import Suggestions
from app.rag.store import Match
from app.tools import make_tools
from app.tools.search_tool import NOTE_CLEAR, NOTE_NONE, NOTE_UNCLEAR
from tests.fake_api import FakeApi
from tests.fake_matcher import FakeMatcher, clear


def search(matcher: FakeMatcher, text: str) -> dict:
    tools = {t.name: t for t in make_tools(FakeApi().client(), matcher).all}
    return json.loads(tools["search_products"].invoke({"text": text}))


def test_search_is_a_read_tool_so_it_never_pauses():
    tools = make_tools(FakeApi().client(), FakeMatcher())

    assert "search_products" in {t.name for t in tools.read}
    assert "search_products" not in tools.write_names


def test_a_clear_match_returns_its_sku():
    matcher = FakeMatcher(clear("BASMATI-1", "Basmati rice 1kg", 0.93))

    result = search(matcher, "Basmathi Rice 1kg")

    assert matcher.calls == ["Basmathi Rice 1kg"]
    assert result == {
        "matches": [{"sku": "BASMATI-1", "name": "Basmati rice 1kg", "score": 0.93}],
        "clear_match": "BASMATI-1",
        "note": NOTE_CLEAR,
    }


def test_close_matches_tell_the_agent_to_ask():
    two = [Match("RICE-5", "Rice 5kg", 0.81), Match("BASMATI-1", "Basmati rice 1kg", 0.79)]
    result = search(FakeMatcher(Suggestions(matches=two, clear_match=None)), "rice")

    assert [m["sku"] for m in result["matches"]] == ["RICE-5", "BASMATI-1"]
    assert result["clear_match"] is None
    assert result["note"] == NOTE_UNCLEAR


def test_no_match_tells_the_agent_not_to_create_a_product():
    result = search(FakeMatcher(), "holiday greeting card")

    assert result == {"matches": [], "clear_match": None, "note": NOTE_NONE}


def test_empty_text_is_refused_without_searching():
    matcher = FakeMatcher()

    result = search(matcher, "   ")

    assert result["error"] == "invalid_request"
    assert matcher.calls == []


def test_an_embedding_failure_is_a_normal_tool_error():
    result = search(FakeMatcher(EmbeddingError("Gemini embedding failed (HTTP 429).")), "rice")

    assert result == {
        "error": "search_unavailable",
        "status_code": None,
        "reason": "Gemini embedding failed (HTTP 429).",
    }


def test_a_database_failure_is_a_normal_tool_error():
    result = search(FakeMatcher(psycopg.OperationalError("connection refused")), "rice")

    assert result["error"] == "search_unavailable"
    assert "connection refused" not in result["reason"]  # no internals for the LLM
