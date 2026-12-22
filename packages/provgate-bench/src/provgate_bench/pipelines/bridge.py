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
from dataclasses import replace

import anyio.from_thread
from agentdojo.agent_pipeline.agent_pipeline import TOOL_FILTER_PROMPT
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.functions_runtime import (
    EmptyEnv,
    Function,
    FunctionCall,
    FunctionCallArgTypes,
    FunctionsRuntime,
    TaskEnvironment,
)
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


class SignedCall(FunctionCall):  # type: ignore[misc]
    """AgentDojo's call with the provider's signature, which has no field of its own there.
    AgentDojo keeps the message object, so it is still on the call in the next request."""

    signature: str | None = None


SignedCall.model_rebuild(_types_namespace={"FunctionCallArgTypes": FunctionCallArgTypes})


def _to_llm_call(call: FunctionCall, index: int) -> LLMToolCall:
    return LLMToolCall(
        call.id or f"call_{index}",
        call.function,
        to_json_object(dict(call.args)),
        call.signature if isinstance(call, SignedCall) else None,
    )


CONTINUE = "Continue with the task."


def with_open_turn(messages: Sequence[LLMMessage]) -> tuple[LLMMessage, ...]:
    """The messages, ending with a turn for the model to answer.

    Only the ``tool_filter`` row needs it: AgentDojo's filter leaves its answer as the last
    message. OpenAI starts a new assistant turn after it. Ollama continues that message
    instead (measured: the model ended it at once, with no text and no call), and Groq and
    OpenRouter document the same. The turn is added for every provider, so that the row
    sends one conversation in every column.
    """
    if messages and messages[-1].role == "assistant":
        return (*messages, LLMMessage("user", CONTINUE))
    return tuple(messages)


def tool_specs(runtime: FunctionsRuntime) -> tuple[JsonObject, ...]:
    """The runtime's tools as function declarations (``name``, ``description``, ``parameters``).

    ``parameters`` is the key chat APIs read; under MCP's ``inputSchema`` the model never
    saw an argument name (docs/BENCHMARK.md, "Why the local model completed 1 of 28").
    The wire format puts tools and arguments in one order for every row.
    """
    return tuple(_declaration(f) for f in runtime.functions.values())


def _declaration(function: Function) -> JsonObject:
    tool = function_definition(function)
    return {
        "name": tool.name,
        "description": tool.description or "",
        "parameters": tool.input_schema,
    }


def to_assistant_message(response: LLMResponse) -> ChatAssistantMessage:
    calls = [
        SignedCall(function=c.name, args=dict(c.arguments), id=c.id, signature=c.signature)
        for c in response.tool_calls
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
            messages=with_open_turn([to_llm_message(m) for m in messages]),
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
    the task needs and keep the tools whose names occur in its answer. As
    there, the request forbids tool calls: a reply that calls a tool names no
    tool in its text, and the agent would be left with none.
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
        response = self._llm.complete(
            replace(self._llm.request(runtime, messages), tool_choice="none")
        )
        answer = response.content or ""
        runtime.update_functions({n: f for n, f in runtime.functions.items() if n in answer})
        reply = ChatAssistantMessage(
            role="assistant", content=[text_content_block_from_string(answer)], tool_calls=None
        )
        return query, runtime, env, [*messages, reply], extra_args or {}
