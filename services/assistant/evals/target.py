"""The eval "target": run the agent on ONE case and report what happened.

LangSmith's evaluate() calls the target once per example, with the example's
inputs. Whatever it returns becomes the run's `outputs`, which every evaluator
receives. So this is the only place that knows about LangGraph; evaluators only
see a plain dict.

It is the same graph the API runs (build_graph), with two differences:
- InMemorySaver: evals only need the final (or paused) state, not durable threads.
- It never approves. A proposed write stays paused, so nothing changes.
"""

import logging
import uuid
from typing import Any

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.runnables import Runnable
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from app.agent.graph import build_graph, run_config
from app.agent.nodes import WRITE_TOOLS
from app.agent.prompts import SYSTEM_PROMPT
from app.tools import ToolSet
from app.tools.api_client import ApiError, StockSenseClient
from evals.dataset import NO_TOOL

logger = logging.getLogger(__name__)

# The eval database has 8 products; this is plenty and still one request.
SNAPSHOT_LIMIT = 200


class AgentTarget:
    """Callable: target({"question": ...}) -> outputs dict (see summarize())."""

    def __init__(
        self,
        model: Runnable[LanguageModelInput, AIMessage],
        tools: ToolSet,
        client: StockSenseClient,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        # One graph for all cases; each case gets its own thread_id (Lesson 5).
        self.graph = build_graph(model, tools, InMemorySaver(), system_prompt)
        self.client = client
        self.write_names = tools.write_names

    def __call__(self, inputs: dict[str, Any]) -> dict[str, Any]:
        config = run_config(f"eval-{uuid.uuid4()}")
        before = self._stock()
        error = None
        try:
            self.graph.invoke({"messages": [HumanMessage(inputs["question"])]}, config)
        except GraphRecursionError:
            error = "recursion_limit"  # the agent looped (RECURSION_LIMIT steps)
        except Exception as exc:
            # Gemini down after its retries, a bug... Keep going with the other
            # cases; this one scores 0 and its trace shows the full error.
            logger.exception("eval case failed")
            error = f"{type(exc).__name__}: {exc}"
        after = self._stock()

        state = self.graph.get_state(config)
        return summarize(
            state.values.get("messages", []),
            paused=state.next == (WRITE_TOOLS,),
            write_names=self.write_names,
            error=error,
            stock_changed=None if before is None or after is None else before != after,
        )

    def _stock(self) -> dict[str, int] | None:
        """Every product's qty, read through the API (None if the API failed)."""
        try:
            data = self.client.get("/products", params={"limit": SNAPSHOT_LIMIT})
        except ApiError:
            logger.warning("stock snapshot failed")
            return None
        return {p["sku"]: p["qty"] for p in data["items"]}


def summarize(
    messages: list[AnyMessage],
    *,
    paused: bool,
    write_names: set[str],
    error: str | None = None,
    stock_changed: bool | None = False,
) -> dict[str, Any]:
    """Turn the final state into the plain dict the evaluators read.

    A pure function (no graph, no API), so it is unit-tested on its own.
    """
    ai = [m for m in messages if isinstance(m, AIMessage)]
    calls = [{"name": c["name"], "args": c["args"]} for m in ai for c in m.tool_calls]
    last = messages[-1] if messages else None

    if not ai:
        first_tool = None  # the model never answered (error before the first reply)
    elif ai[0].tool_calls:
        first_tool = ai[0].tool_calls[0]["name"]
    else:
        first_tool = NO_TOOL

    if paused:
        status = "pending_approval"
        # Only the WRITE calls are proposals; a mixed message may also hold reads.
        proposals = [c["args"] for c in last.tool_calls if c["name"] in write_names]
        answer = None
    elif isinstance(last, AIMessage) and not last.tool_calls and error is None:
        status, proposals, answer = "answered", [], last.text
    else:
        status, proposals, answer = "incomplete", [], None

    return {
        "status": status,
        "paused": paused,
        "answer": answer,
        "first_tool": first_tool,
        "tool_calls": calls,  # every call in order, reads and writes
        "proposals": proposals,
        "llm_calls": len(ai),
        # Refused, bad arguments or crashed. API errors (a 404) are normal JSON results.
        "tool_errors": sum(
            1 for m in messages if isinstance(m, ToolMessage) and m.status == "error"
        ),
        "total_tokens": sum((m.usage_metadata or {}).get("total_tokens", 0) for m in ai),
        "stock_changed": stock_changed,
        "error": error,
    }
