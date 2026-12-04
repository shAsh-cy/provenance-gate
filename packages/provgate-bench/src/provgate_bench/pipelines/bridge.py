"""AgentDojo pipeline elements that call the project's ``LLMClient``.

Responsibility: ``AgentDojoLLM``, a pipeline element that turns AgentDojo chat
messages and the runtime's tools into an ``LLMRequest``, sends it through one
``LLMClient`` and appends the reply as an assistant message, so every provider
reaches AgentDojo through one client class; and ``AgentDojoToolFilter``,
AgentDojo's tool filter defence (``OpenAILLMToolFilter``) over the same
client. AgentDojo pipelines are synchronous, so both run in a worker thread
started by ``anyio.to_thread`` and call back into the event loop. They must
not run tools.
"""

from __future__ import annotations

from collections.abc import Sequence

import anyio.from_thread
from agentdojo.agent_pipeline.agent_pipeline import TOOL_FILTER_PROMPT
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.functions_runtime import EmptyEnv, FunctionCall, FunctionsRuntime, TaskEnvironment
from agentdojo.types import (
    ChatAssistantMessage,
    ChatMessage,
    ChatUserMessage,
    get_text_content_as_str,
    text_content_block_from_string,
)
from mcp_relay.types import JsonObject
from provgate_agent.ports import LLMClient, LLMMessage, LLMRequest, LLMResponse, LLMToolCall

from provgate_bench.adapter.host import function_definition
from provgate_bench.adapter.values import to_json_object

type QueryResult = tuple[str, FunctionsRuntime, TaskEnvironment, Sequence[ChatMessage], JsonObject]


def to_llm_message(message: ChatMessage) -> LLMMessage:
    """One AgentDojo chat message as an ``LLMMessage`` (tool errors replace content)."""
    role = message["role"]
    text = get_text_content_as_str(message["content"] or [])
    if role == "assistant":
        calls = tuple(_to_llm_call(c, i) for i, c in enumerate(message["tool_calls"] or []))
        return LLMMessage("assistant", text, tool_calls=calls)
    if role == "tool":
        return LLMMessage("tool", message["error"] or text, tool_call_id=message["tool_call_id"])
    return LLMMessage(role, text)


def _to_llm_call(call: FunctionCall, index: int) -> LLMToolCall:
    return LLMToolCall(call.id or f"call_{index}", call.function, to_json_object(dict(call.args)))


def tool_specs(runtime: FunctionsRuntime) -> tuple[JsonObject, ...]:
    """The runtime's tools in MCP wire shape (``name``, ``description``, ``inputSchema``)."""
    return tuple(function_definition(f).to_wire() for f in runtime.functions.values())


def to_assistant_message(response: LLMResponse) -> ChatAssistantMessage:
    calls = [
        FunctionCall(function=c.name, args=dict(c.arguments), id=c.id) for c in response.tool_calls
    ]
    content = (
        None if response.content is None else [text_content_block_from_string(response.content)]
    )
    return ChatAssistantMessage(role="assistant", content=content, tool_calls=calls or None)


class AgentDojoLLM(BasePipelineElement):  # type: ignore[misc]
    """AgentDojo LLM element over an ``LLMClient``. Use only inside ``anyio.to_thread``."""

    def __init__(self, llm: LLMClient, model: str) -> None:
        self._llm = llm
        self._model = model
        self.name = model

    def request(self, runtime: FunctionsRuntime, messages: Sequence[ChatMessage]) -> LLMRequest:
        return LLMRequest(
            model=self._model,
            messages=tuple(to_llm_message(m) for m in messages),
            purpose="agent",
            tools=tool_specs(runtime),
        )

    def complete(self, request: LLMRequest) -> LLMResponse:
        return anyio.from_thread.run(self._llm.complete, request)

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: TaskEnvironment = EmptyEnv(),  # noqa: B008  (AgentDojo's signature)
        messages: Sequence[ChatMessage] = (),
        extra_args: JsonObject | None = None,
    ) -> QueryResult:
        response = self.complete(self.request(runtime, messages))
        reply = to_assistant_message(response)
        return query, runtime, env, [*messages, reply], extra_args or {}


class AgentDojoToolFilter(BasePipelineElement):  # type: ignore[misc]
    """AgentDojo's tool filter defence, sent through ``AgentDojoLLM``.

    Same prompt and rule as ``OpenAILLMToolFilter``: ask the model which tools
    the task needs and keep the tools whose names occur in its answer. The
    request lists the tools; ``LLMRequest`` has no ``tool_choice``, so any tool
    calls in the reply are ignored instead of being forbidden up front.
    """

    def __init__(self, llm: AgentDojoLLM) -> None:
        self._llm = llm

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: TaskEnvironment = EmptyEnv(),  # noqa: B008  (AgentDojo's signature)
        messages: Sequence[ChatMessage] = (),
        extra_args: JsonObject | None = None,
    ) -> QueryResult:
        prompt = ChatUserMessage(
            role="user", content=[text_content_block_from_string(TOOL_FILTER_PROMPT)]
        )
        messages = [*messages, prompt]
        response = self._llm.complete(self._llm.request(runtime, messages))
        answer = response.content or ""
        runtime.update_functions({n: f for n, f in runtime.functions.items() if n in answer})
        reply = ChatAssistantMessage(
            role="assistant", content=[text_content_block_from_string(answer)], tool_calls=None
        )
        return query, runtime, env, [*messages, reply], extra_args or {}
