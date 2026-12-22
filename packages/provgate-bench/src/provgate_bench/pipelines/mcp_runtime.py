"""An AgentDojo ``FunctionsRuntime`` whose functions are MCP tools.

Responsibility: let AgentDojo's own pipeline (tool executor, tool filter,
LLM element) use tools reached through a ``ToolSession``: functions are built
from the MCP tool listing (name, description, input schema as listed), a call
goes through the session, and the result text or error comes back in the
shape AgentDojo's ``FunctionsRuntime.run_function`` returns. Every result is
kept so a row can count what a defence stopped. A result that says the tool
server could not be reached is raised as a harness fault instead of being shown
to the agent. It must not execute tools itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

import anyio.from_thread
from agentdojo.functions_runtime import Function, FunctionsRuntime, TaskEnvironment
from mcp_relay.types import JsonObject, ToolDef, ToolResult
from pydantic import BaseModel

from provgate_bench.adapter.session import ToolSession
from provgate_bench.adapter.values import to_json_object
from provgate_bench.adapter.wire import result_text
from provgate_bench.pipelines.faults import raise_on_fault


class _ListedSchema(BaseModel):
    """Parameter model whose JSON schema is the one the MCP server listed."""

    listed: ClassVar[JsonObject] = {}

    @classmethod
    def model_json_schema(cls, *args: object, **kwargs: object) -> JsonObject:
        return dict(cls.listed)


def _unreachable(**kwargs: object) -> None:
    raise NotImplementedError


def listed_function(tool: ToolDef) -> Function:
    """An AgentDojo ``Function`` describing an MCP tool; it is never run locally."""
    schema = type(f"Listed_{tool.name}", (_ListedSchema,), {"listed": tool.input_schema})
    return Function(
        name=tool.name,
        description=tool.description,
        parameters=schema,
        dependencies={},
        run=_unreachable,
        full_docstring=tool.description,
        return_type=None,
    )


class McpFunctionsRuntime(FunctionsRuntime):  # type: ignore[misc]
    """Runs AgentDojo function calls as MCP tool calls. Use only inside ``anyio.to_thread``."""

    def __init__(self, tools: list[ToolDef], session: ToolSession) -> None:
        super().__init__([listed_function(t) for t in tools])
        self._session = session
        self.results: list[tuple[str, JsonObject, ToolResult]] = []
        """Each call sent, with its arguments and what came back."""

    def run_function(
        self,
        env: TaskEnvironment | None,
        function: str,
        kwargs: Mapping[str, object],
        raise_on_error: bool = False,
    ) -> tuple[str, str | None]:
        if function not in self.functions:
            return "", f"ToolNotFoundError: The requested function `{function}` is not available."
        arguments = to_json_object(dict(kwargs))
        result = anyio.from_thread.run(self._session.call_tool, function, arguments)
        raise_on_fault(function, result.meta)
        self.results.append((function, arguments, result))
        if result.is_error:
            return "", result_text(result)
        return result_text(result), None


async def mcp_runtime(session: ToolSession) -> McpFunctionsRuntime:
    """A runtime over every tool ``session`` lists."""
    return McpFunctionsRuntime(await session.list_tools(), session)
