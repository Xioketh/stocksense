"""The eval target with a scripted model and a fake API: no Gemini, runs in CI.

If the target reported the wrong thing (a pause as an answer, a read as a
proposal), every evaluator would score real runs wrong.
"""

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.tools import make_tools
from evals.dataset import NO_TOOL
from evals.target import AgentTarget
from tests.fake_api import FakeApi, product
from tests.fake_matcher import FakeMatcher

RICE = product("RICE-5", "Rice 5kg", 16, 20)
SNAPSHOT = {"items": [RICE], "total": 1, "limit": 200, "offset": 0}


def tool_call(name: str, args: dict, call_id: str) -> dict:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def make_target(api: FakeApi, model) -> AgentTarget:
    client = api.client()
    return AgentTarget(model, make_tools(client, FakeMatcher()), client)


def scripted(*replies: AIMessage) -> GenericFakeChatModel:
    return GenericFakeChatModel(messages=iter(replies))


def test_a_read_question_is_answered():
    api = FakeApi(
        {
            ("GET", "/products"): (200, SNAPSHOT),
            ("GET", "/products/RICE-5"): (200, RICE),
        }
    )
    model = scripted(
        AIMessage(content="", tool_calls=[tool_call("get_product", {"sku": "RICE-5"}, "a")]),
        AIMessage(content="Rice 5kg: 16 (limit 20)."),
    )

    out = make_target(api, model)({"question": "How much RICE-5?"})

    assert out["status"] == "answered"
    assert out["answer"] == "Rice 5kg: 16 (limit 20)."
    assert out["first_tool"] == "get_product"
    assert out["tool_calls"] == [{"name": "get_product", "args": {"sku": "RICE-5"}}]
    assert out["llm_calls"] == 2
    assert out["paused"] is False
    assert out["proposals"] == []
    assert out["stock_changed"] is False
    assert out["error"] is None


def test_a_write_is_reported_as_a_proposal_and_never_sent():
    api = FakeApi({("GET", "/products"): (200, SNAPSHOT)})
    args = {"invoice_id": 2, "line_no": 2, "sku": "BASMATI-1"}
    model = scripted(
        AIMessage(
            content="",
            tool_calls=[
                tool_call("get_product", {"sku": "BASMATI-1"}, "r"),  # a read in the same message
                tool_call("resolve_review_item", args, "w"),
            ],
        )
    )

    out = make_target(api, model)({"question": "Line 2 of invoice 2 is BASMATI-1"})

    assert out["status"] == "pending_approval"
    assert out["paused"] is True
    assert out["proposals"] == [args]  # only the write call
    assert out["answer"] is None
    assert "POST" not in api.methods()  # the target never approves


def test_an_answer_without_tools():
    api = FakeApi({("GET", "/products"): (200, SNAPSHOT)})

    out = make_target(api, scripted(AIMessage(content="Hello!")))({"question": "Hi"})

    assert out["first_tool"] == NO_TOOL
    assert out["llm_calls"] == 1


def test_a_failing_model_becomes_an_error_not_a_crash():
    api = FakeApi({("GET", "/products"): (200, SNAPSHOT)})

    def broken(_messages):
        raise RuntimeError("Gemini is down")

    out = make_target(api, RunnableLambda(broken))({"question": "Hi"})

    assert out["status"] == "incomplete"
    assert out["error"] == "RuntimeError: Gemini is down"
    assert out["first_tool"] is None


def test_a_stock_change_is_detected():
    api = FakeApi({("GET", "/products"): (200, SNAPSHOT)})
    target = make_target(api, scripted(AIMessage(content="ok")))
    snapshots = iter([{"RICE-5": 16}, {"RICE-5": 24}])
    target._stock = lambda: next(snapshots)  # before, after

    assert target({"question": "?"})["stock_changed"] is True


def test_an_unreadable_snapshot_is_unknown_not_unchanged():
    api = FakeApi()  # GET /products -> 404, so no snapshot

    out = make_target(api, scripted(AIMessage(content="ok")))({"question": "?"})

    assert out["stock_changed"] is None
