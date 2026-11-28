"""A scripted chat model that streams like Gemini does: text first, then tool calls.

Why not GenericFakeChatModel as is? When it STREAMS, it splits the text into
chunks but drops tool_calls. From A5 the graph streams (stream_mode="messages"
makes every model.invoke() stream under the hood), so a scripted proposal would
silently turn into an empty answer. Real Gemini streams tool calls fine.
"""

import json
import re
from collections.abc import Iterator
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGenerationChunk


class StreamingFakeChatModel(GenericFakeChatModel):
    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        # _generate takes the next scripted reply (same as invoke() would).
        reply: AIMessage = self._generate(messages, stop=stop, **kwargs).generations[0].message

        # 1. The text, word by word (spaces kept), like tokens.
        for word in re.split(r"(\s+)", reply.text):
            if word:
                yield self._emit(AIMessageChunk(content=word), run_manager)

        # 2. The tool calls and extra fields (Gemini's thought signatures) in one last chunk.
        if reply.tool_calls or reply.additional_kwargs:
            chunks = [
                tool_call_chunk(name=c["name"], args=json.dumps(c["args"]), id=c["id"], index=i)
                for i, c in enumerate(reply.tool_calls)
            ]
            last = AIMessageChunk(
                content="", tool_call_chunks=chunks, additional_kwargs=reply.additional_kwargs
            )
            yield self._emit(last, run_manager)

    @staticmethod
    def _emit(
        chunk: AIMessageChunk, run_manager: CallbackManagerForLLMRun | None
    ) -> ChatGenerationChunk:
        generation = ChatGenerationChunk(message=chunk)
        if run_manager:
            # This callback is what LangGraph's stream_mode="messages" listens to.
            run_manager.on_llm_new_token(chunk.text, chunk=generation)
        return generation
