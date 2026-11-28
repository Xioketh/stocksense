"""Threads: one conversation each, saved in Postgres, resumable after a restart.

Endpoints are plain `def` (sync). FastAPI runs them in its thread pool, so a
slow Gemini call blocks one worker thread, not the whole server. The streaming
endpoint is a sync generator: FastAPI pulls each event in the thread pool too.
"""

import uuid
from collections.abc import Iterator
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.agent.assistant import Assistant
from app.schemas import (
    ApproveIn,
    MessageIn,
    RejectIn,
    ThreadCreated,
    ThreadOut,
    TurnOut,
    to_sse,
)
from app.security import require_api_key

router = APIRouter(prefix="/threads", tags=["threads"], dependencies=[Depends(require_api_key)])


def get_assistant(request: Request) -> Assistant:
    """The Assistant built once at startup (main.py lifespan). Tests override this."""
    return request.app.state.assistant


@router.post("", status_code=status.HTTP_201_CREATED)
def create_thread() -> ThreadCreated:
    """A new thread id. Nothing is saved until its first message."""
    return ThreadCreated(thread_id=uuid.uuid4())


@router.post("/{thread_id}/messages")
def send_message(
    thread_id: UUID, body: MessageIn, assistant: Assistant = Depends(get_assistant)
) -> TurnOut:
    """Ask something. Returns the answer, or the proposed change waiting for approval.

    409 if a change is already waiting: approve or reject it first.
    """
    return TurnOut.from_turn(assistant.send_message(str(thread_id), body.text))


def ready_to_send(thread_id: UUID, assistant: Assistant = Depends(get_assistant)) -> Assistant:
    """Runs BEFORE the streaming endpoint starts, so its 409s are normal JSON errors.

    Inside a streaming endpoint it's too late: the 200 is sent before the
    generator's first line runs, and an exception there gives an empty stream.
    """
    assistant.check_can_send(str(thread_id))
    return assistant


@router.post(
    "/{thread_id}/messages/stream",
    response_class=EventSourceResponse,
    responses={409: {"description": "A change is waiting for approval, or the thread is busy"}},
)
def stream_message(
    thread_id: UUID, body: MessageIn, assistant: Assistant = Depends(ready_to_send)
) -> Iterator[ServerSentEvent]:
    """Ask something and get the answer as Server-Sent Events, token by token.

    Events: token, tool_call, then exactly one of done (same body as
    POST /messages) or error. Try it: curl -N (no buffering).
    """
    for event in assistant.stream_message(str(thread_id), body.text):
        yield to_sse(event)


@router.get("/{thread_id}")
def get_thread(thread_id: UUID, assistant: Assistant = Depends(get_assistant)) -> ThreadOut:
    return ThreadOut.from_turn(assistant.get_thread(str(thread_id)))


@router.post("/{thread_id}/approve")
def approve(
    thread_id: UUID,
    body: ApproveIn | None = None,
    assistant: Assistant = Depends(get_assistant),
) -> TurnOut:
    """Run the waiting change. Optional edits change arguments first (e.g. a different SKU)."""
    edits = body.as_dict() if body else None
    return TurnOut.from_turn(assistant.approve(str(thread_id), edits))


@router.post("/{thread_id}/reject")
def reject(
    thread_id: UUID,
    body: RejectIn | None = None,
    assistant: Assistant = Depends(get_assistant),
) -> TurnOut:
    """Cancel the waiting change. Nothing is sent to the API; the assistant replies."""
    return TurnOut.from_turn(assistant.reject(str(thread_id), body.reason if body else None))
