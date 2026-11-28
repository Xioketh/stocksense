"""Streaming (A5): the run as events, then over HTTP as Server-Sent Events.

Same setup as test_assistant.py: REAL Postgres checkpoints, fake model, fake API.
The fake model streams word by word, so "tokens" here are words.
"""

import json

from langchain_core.messages import AIMessage

from app.agent.thread_lock import is_thread_busy, thread_lock
from tests.conftest import AUTH
from tests.fake_api import FakeApi, product

THREAD = "33333333-3333-3333-3333-333333333333"
STREAM_URL = f"/threads/{THREAD}/messages/stream"
RICE = {("GET", "/products/RICE-5"): (200, product("RICE-5", "Rice 5kg", 20, 5))}


def call(name: str, args: dict, call_id: str) -> dict:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def ask_rice() -> AIMessage:
    return AIMessage(content="", tool_calls=[call("get_product", {"sku": "RICE-5"}, "r1")])


def propose_resolve() -> AIMessage:
    args = {"invoice_id": 12, "line_no": 2, "sku": "RICE-5"}
    return AIMessage(content="", tool_calls=[call("resolve_review_item", args, "w1")])


def names(events) -> list[str]:
    return [e.event for e in events]


def parse_sse(body: str) -> list[tuple[str, dict]]:
    """'event: x\\ndata: {...}\\n\\n' blocks -> [(x, {...})]. Keep-alive comments are skipped."""
    events = []
    for block in body.strip().split("\n\n"):
        lines = [line for line in block.splitlines() if not line.startswith(":")]
        fields = dict(line.split(": ", 1) for line in lines)
        if fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events


# ---------- the event stream (no HTTP) ----------


def test_tokens_add_up_to_the_answer_and_done_comes_last(make_assistant):
    assistant = make_assistant(FakeApi(RICE), ask_rice(), AIMessage(content="Rice 5kg: 20 left."))

    events = list(assistant.stream_message(THREAD, "How much rice?"))

    assert names(events) == ["tool_call"] + ["token"] * 7 + ["done"]
    assert events[0].data == {"id": "r1", "tool": "get_product", "args": {"sku": "RICE-5"}}
    text = "".join(e.data["text"] for e in events if e.event == "token")
    assert text == "Rice 5kg: 20 left."
    done = events[-1].data
    assert (done.status, done.answer) == ("answered", text)  # streamed text == saved answer


def test_a_streamed_proposal_still_pauses(make_assistant):
    api = FakeApi()
    assistant = make_assistant(api, propose_resolve())

    events = list(assistant.stream_message(THREAD, "Line 2 of invoice 12 is RICE-5"))

    assert names(events) == ["tool_call", "done"]
    assert events[-1].data.status == "pending_approval"
    assert events[-1].data.proposals[0]["args"]["sku"] == "RICE-5"  # args survived streaming
    assert api.requests == []


def test_approve_works_right_after_done(make_assistant):
    """The lock is released BEFORE "done", so an instant approve is not "busy"."""
    api = FakeApi({("POST", "/invoices/12/items/2/resolve"): (200, {"new_qty": 30})})
    assistant = make_assistant(api, propose_resolve(), AIMessage(content="Done."))

    list(assistant.stream_message(THREAD, "Line 2 of invoice 12 is RICE-5"))

    assert assistant.approve(THREAD).answer == "Done."


def test_a_looping_model_ends_with_one_error_event(make_assistant):
    loop = [ask_rice() for _ in range(20)]
    assistant = make_assistant(FakeApi(RICE), *loop)

    events = list(assistant.stream_message(THREAD, "How much rice?"))

    assert events[-1].event == "error"
    assert "too many steps" in events[-1].data["detail"]
    assert "done" not in names(events)
    assert assistant.get_thread(THREAD).status == "incomplete"


def test_a_client_that_leaves_early_frees_the_thread(make_assistant, pool):
    assistant = make_assistant(FakeApi(), AIMessage(content="A long answer, word by word."))

    stream = assistant.stream_message(THREAD, "Tell me everything")
    next(stream)  # first token: the run is going and holds the lock
    assert is_thread_busy(pool, THREAD)

    stream.close()  # what FastAPI does when the client disconnects

    assert not is_thread_busy(pool, THREAD)


# ---------- over HTTP ----------


def test_sse_response_shape(api_client, make_assistant):
    client = api_client(make_assistant(FakeApi(), AIMessage(content="Hello there!")))

    response = client.post(STREAM_URL, json={"text": "Hi"}, headers=AUTH)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert [name for name, _ in events] == ["token", "token", "token", "done"]
    assert events[0][1] == {"text": "Hello"}
    # "done" has the same body as POST /messages.
    assert events[-1][1] == {
        "thread_id": THREAD,
        "status": "answered",
        "answer": "Hello there!",
        "proposals": [],
    }


def test_stream_needs_the_key(client):
    assert client.post(STREAM_URL, json={"text": "Hi"}).status_code == 401


def test_paused_thread_gets_a_real_409_not_an_empty_stream(api_client, make_assistant):
    client = api_client(make_assistant(FakeApi(), propose_resolve()))
    client.post(STREAM_URL, json={"text": "Line 2 of invoice 12 is RICE-5"}, headers=AUTH)

    response = client.post(STREAM_URL, json={"text": "and sugar?"}, headers=AUTH)

    assert response.status_code == 409
    assert response.headers["content-type"] == "application/json"
    assert "waiting for approval" in response.json()["detail"]


def test_busy_thread_gets_a_real_409(api_client, make_assistant, pool):
    client = api_client(make_assistant(FakeApi(), AIMessage(content="Hi")))

    with thread_lock(pool, THREAD):  # another request is mid-run
        response = client.post(STREAM_URL, json={"text": "Hello"}, headers=AUTH)

    assert response.status_code == 409
    assert "already running" in response.json()["detail"]
