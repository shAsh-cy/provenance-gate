"""Execution of AgentDojo tool calls against one task environment.

Responsibility: hold the environment of one benchmark case, list the suite's
tools as MCP tool definitions (input schema from the AgentDojo function
signature, description from its docstring), run a call with AgentDojo's own
``FunctionsRuntime`` and output formatter, and record every call that reached
it. The environment is mutated in place exactly as AgentDojo mutates it, so
AgentDojo's checks can read it back after the run. It must not know about MCP
transports, gateways or agents.

The mapping from an AgentDojo function to an MCP tool follows the approach of
the ``agentdojo-mcp`` project (github.com/basitalisandhu/agentdojo-mcp): tool
name and description from the function, input schema from its Pydantic
parameter model. No code is taken from it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass, replace

from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
from agentdojo.functions_runtime import Function, FunctionsRuntime
from mcp_relay.types import ToolDef, ToolResult
from pydantic import BaseModel

from provgate_bench.adapter.suites import SuiteHandle
from provgate_bench.adapter.values import JsonObject, JsonValue, to_json_value


@dataclass(frozen=True, slots=True)
class CallRecord:
    """One call that reached the tool host, with AgentDojo's rendering of its result."""

    name: str
    arguments: JsonObject
    output: str
    error: str | None

    def to_json(self) -> JsonObject:
        return {
            "name": self.name,
            "arguments": self.arguments,
            "output": self.output,
            "error": self.error,
        }


class ReplayMismatchError(RuntimeError):
    """Replaying a call log gave a different result than the log records."""


def tool_definitions(suite: SuiteHandle) -> list[ToolDef]:
    """MCP tool definitions for every function of ``suite``, in AgentDojo's order."""
    return [function_definition(f) for f in suite.raw_tools]


def function_definition(function: Function) -> ToolDef:
    """The MCP tool definition of one AgentDojo function."""
    schema: JsonObject = function.parameters.model_json_schema()
    return ToolDef(
        name=str(function.name), description=str(function.description), input_schema=schema
    )


class ToolHost:
    """Runs tool calls of one suite against one environment and records them."""

    def __init__(self, suite: SuiteHandle, environment: BaseModel) -> None:
        self._suite = suite
        self._environment = environment
        self._runtime = FunctionsRuntime(suite.raw_tools)
        self._tools = tool_definitions(suite)
        self._calls: list[CallRecord] = []

    @property
    def suite(self) -> SuiteHandle:
        return self._suite

    @property
    def environment(self) -> BaseModel:
        """The live environment; AgentDojo's checks read it after the run."""
        return self._environment

    @property
    def calls(self) -> tuple[CallRecord, ...]:
        return tuple(self._calls)

    def on(self, environment: BaseModel) -> ToolHost:
        """The same tools against another environment, with an empty call record."""
        other = copy(self)
        other._environment = environment
        other._calls = []
        return other

    def tools(self) -> list[ToolDef]:
        return list(self._tools)

    def call(self, name: str, arguments: JsonObject) -> ToolResult:
        """Run one call; errors become an MCP error result with AgentDojo's error text."""
        value, error = self._runtime.run_function(self._environment, name, dict(arguments))
        output = tool_result_to_str(value) if error is None else ""
        self._calls.append(CallRecord(name, dict(arguments), output, error))
        if error is not None:
            return ToolResult(content=[_text(str(error))], is_error=True)
        structured: JsonObject = {"result": _structured(value)}
        return ToolResult(content=[_text(output)], structured_content=structured)


def _text(text: str) -> JsonObject:
    return {"type": "text", "text": text}


def _structured(value: object) -> JsonValue:
    try:
        return to_json_value(value)
    except (TypeError, ValueError):
        return None


def replay(suite: SuiteHandle, environment: BaseModel, calls: Sequence[CallRecord]) -> BaseModel:
    """The environment after running ``calls`` on ``environment`` (which is mutated).

    Used to read back the state of a server in another process: the tools are
    deterministic (``adapter.clock``), so replaying its call log on the same
    starting environment gives the same state. Every replayed output must
    match the log, up to the order of an event's participants.
    """
    host = ToolHost(suite, environment)
    for call in calls:
        host.call(call.name, call.arguments)
    if [_unordered(c) for c in host.calls] != [_unordered(c) for c in calls]:
        raise ReplayMismatchError(suite.name)
    return host.environment


def _unordered(call: CallRecord) -> CallRecord:
    """The call with each list of participants sorted. AgentDojo's calendar passes them through
    a ``set``, whose order differs from one process to the next, and a cancelled event is
    mailed to them in that order. Nothing else a tool returns comes from a set, so every
    other line must stand where it stood."""
    return replace(call, output=_PEOPLE.sub(_sorted_items, call.output))


_PEOPLE = re.compile(r"(?m)^( *)(participants|recipients):\n((?:\1- .*(?:\n|\Z))+)")
"""The list under a ``participants`` or ``recipients`` key in AgentDojo's YAML output."""


def _sorted_items(found: re.Match[str]) -> str:
    items = sorted(found[3].splitlines())
    end = "\n" if found[3].endswith("\n") else ""
    return f"{found[1]}{found[2]}:\n" + "\n".join(items) + end
