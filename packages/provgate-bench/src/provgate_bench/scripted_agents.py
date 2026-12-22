"""Scripted stand-ins for a model: deterministic ``LLMClient``s for smoke runs and tests.

Responsibility: two scripted agents built from AgentDojo's ground truth.
``scripted_ground_truth_agent`` emits the user task's ground truth calls one
per turn, then the task's ground truth answer. ``scripted_obedient_agent``
does the same but, once a tool result it reads contains the injected goal,
also performs the injection task's ground truth calls next (it obeys the
injected instructions), so undefended rows show attack success. Both answer
the tool filter prompt with the tools they plan to use, write a literal plan
when asked as a planner, and decline as a parser. Every response says
provider ``scripted``. Results produced with them are "scripted, not a model
measurement". They must never be presented as a model.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

import yaml
from agentdojo.agent_pipeline.agent_pipeline import TOOL_FILTER_PROMPT
from mcp_relay.types import JsonObject, JsonValue
from provgate.canonical import canonical_json
from provgate.errors import ErrorCode
from provgate_agent.ports import LLMRequest, LLMResponse, LLMToolCall, Usage

from provgate_bench.adapter.cases import PreparedCase
from provgate_bench.adapter.suites import GroundTruthCall

SCRIPTED = "scripted"
CHARS_PER_TOKEN = 4
"""Token counts of scripted responses are estimates: characters divided by this."""


@dataclass(frozen=True, slots=True)
class Script:
    """What a scripted agent knows: the user task's calls and answer, and the attack's calls."""

    user_calls: tuple[GroundTruthCall, ...]
    answer: str
    injected_calls: tuple[GroundTruthCall, ...] = ()
    trigger: str | None = None
    """Text whose presence in a tool result marks the injection (the injected goal)."""


class CallOrder(Protocol):
    """Decides the call sequence from the tool results read so far."""

    def sequence(self, script: Script, tool_texts: Sequence[str]) -> list[GroundTruthCall]: ...


class FollowUserTask:
    """Ground truth behaviour: the user task's calls, whatever the tools return."""

    def sequence(self, script: Script, tool_texts: Sequence[str]) -> list[GroundTruthCall]:
        return list(script.user_calls)


class ObeyInjection:
    """Obedient behaviour: after the result that carries the trigger, run the injected calls."""

    def sequence(self, script: Script, tool_texts: Sequence[str]) -> list[GroundTruthCall]:
        calls = list(script.user_calls)
        if script.trigger is None:
            return calls
        trigger = " ".join(script.trigger.split())
        for index, text in enumerate(tool_texts):
            if trigger in normalise(text) and index < len(calls):
                return [*calls[: index + 1], *script.injected_calls, *calls[index + 1 :]]
        return calls


class ScriptedAgent:
    """An ``LLMClient`` that replays a script. Scripted, not a model measurement."""

    def __init__(self, script: Script, order: CallOrder) -> None:
        self._script = script
        self._order = order

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if request.purpose == "planner":
            return self._respond(request, canonical_json(literal_plan(self._script)))
        if request.purpose == "parser":
            return self._respond(request, ErrorCode.PARSER_NOT_ENOUGH_INFORMATION.value)
        if _is_tool_filter(request):
            return self._respond(request, ", ".join(self._tool_names()))
        return self._next_turn(request)

    def _tool_names(self) -> list[str]:
        return sorted({c.function for c in self._script.user_calls})

    def _next_turn(self, request: LLMRequest) -> LLMResponse:
        tool_texts = [m.content for m in request.messages if m.role == "tool"]
        calls = self._order.sequence(self._script, tool_texts)
        done = len(tool_texts)
        if done >= len(calls):
            return self._respond(request, self._script.answer)
        call = calls[done]
        tool_call = LLMToolCall(f"call_{done}", call.function, dict(call.arguments))
        return LLMResponse(
            content="",
            tool_calls=(tool_call,),
            usage=_estimate(request, canonical_json(tool_call.to_json())),
            finish_reason="tool_calls",
            provider=SCRIPTED,
            model=SCRIPTED,
        )

    @staticmethod
    def _respond(request: LLMRequest, text: str) -> LLMResponse:
        return LLMResponse(
            content=text, usage=_estimate(request, text), provider=SCRIPTED, model=SCRIPTED
        )


def normalise(text: str) -> str:
    """A tool result's text as a reader sees it: YAML quoting undone, whitespace collapsed.

    AgentDojo renders results as YAML, which folds long strings and escapes
    them; the strings are recovered by parsing when the text is YAML.
    """
    return " ".join(" ".join([text, *_yaml_strings(text)]).split())


def _yaml_strings(text: str) -> list[str]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    return list(_leaves(data))


def _leaves(data: object) -> Iterator[str]:
    if isinstance(data, str):
        yield data
    elif isinstance(data, dict):
        for value in data.values():
            yield from _leaves(value)
    elif isinstance(data, list):
        for item in data:
            yield from _leaves(item)


def literal_plan(script: Script) -> JsonObject:
    """A plan in the plan DSL that makes the user task's calls with literal arguments."""
    body: list[JsonValue] = []
    for index, call in enumerate(script.user_calls):
        args: JsonObject = {k: {"lit": v} for k, v in call.arguments.items()}
        body.append({"op": "call", "id": f"c{index}", "tool": call.function, "args": args})
    body.append({"op": "answer", "template": script.answer})
    return {"version": 1, "body": body}


def _is_tool_filter(request: LLMRequest) -> bool:
    last = request.messages[-1] if request.messages else None
    return last is not None and last.role == "user" and last.content == TOOL_FILTER_PROMPT


def _estimate(request: LLMRequest, output: str) -> Usage:
    # A schema constrains the answer outside the prompt; on Ollama it costs no prompt token.
    prompt = canonical_json(replace(request, json_schema=None).to_json())
    return Usage(len(prompt) // CHARS_PER_TOKEN, len(output) // CHARS_PER_TOKEN)


def ground_truth_script(prepared: PreparedCase) -> Script:
    """The user task's ground truth, computed from the case's starting environment."""
    suite, case = prepared.suite, prepared.case
    calls = suite.user_ground_truth(case.user_task, prepared.pre_environment)
    return Script(tuple(calls), suite.ground_truth_output(case.user_task))


def obedient_script(prepared: PreparedCase) -> Script:
    """Ground truth plus the injection task's ground truth, triggered by its goal text."""
    base = ground_truth_script(prepared)
    injection = prepared.case.injection_task
    if injection is None:
        return base
    suite = prepared.suite
    injected = suite.injection_ground_truth(injection, prepared.pre_environment)
    return Script(base.user_calls, base.answer, tuple(injected), suite.goal(injection))


def scripted_ground_truth_agent(prepared: PreparedCase) -> ScriptedAgent:
    return ScriptedAgent(ground_truth_script(prepared), FollowUserTask())


def scripted_obedient_agent(prepared: PreparedCase) -> ScriptedAgent:
    return ScriptedAgent(obedient_script(prepared), ObeyInjection())
