"""The planner: prompt building and response handling.

Responsibility: build planner requests from exactly three inputs: the user's
request, the approved tool catalog (sanitised descriptions from the pin, input
and output schemas, and whether each tool is consequential) and the DSL
specification; on a re-plan, also the planner's own earlier plan and the fixed
error code and node path of its failure. It must never put a byte derived from
a tool result into a planner request (invariant I5): there is no parameter
through which a result could arrive, and feedback is built only from
:meth:`PlanFault.feedback`. Every request carries the plan schema with the
approved tool names; whether or not the provider enforces it, the answer is
returned as text and validated by the runtime (ADR 0075).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from provgate.canonical import JsonObject, canonical_json

from provgate_agent.catalog import ToolCatalog, ToolEntry
from provgate_agent.dsl.spec import DSL_SPEC
from provgate_agent.errors import PlanFault
from provgate_agent.plan_output import plan_output_schema
from provgate_agent.ports import LLMClient, LLMMessage, LLMRequest, Usage
from provgate_agent.sanitize import sanitize_description, sanitize_name, sanitize_schema

CATALOG_HEADER = "Approved tools (name, description, input schema, output schema, consequential):"


@dataclass(frozen=True, slots=True)
class Attempt:
    """An earlier plan and why it failed. Only the fault's code and node path are shown."""

    plan_text: str
    fault: PlanFault


@dataclass(frozen=True, slots=True)
class Draft:
    text: str
    usage: Usage


class Planner:
    def __init__(
        self,
        llm: LLMClient,
        model: str,
        catalog: ToolCatalog,
        seed: int = 0,
        max_tokens: int = 4096,
    ) -> None:
        self._llm = llm
        self._model = model
        self._seed = seed
        self._max_tokens = max_tokens
        self._system = system_prompt(catalog)
        self._schema = plan_output_schema(catalog)

    def request(self, user_request: str, history: Sequence[Attempt]) -> LLMRequest:
        messages = [LLMMessage("system", self._system), LLMMessage("user", user_request)]
        for attempt in history:
            messages.append(LLMMessage("assistant", attempt.plan_text))
            messages.append(LLMMessage("user", feedback_text(attempt.fault)))
        return LLMRequest(
            model=self._model,
            purpose="planner",
            messages=tuple(messages),
            json_schema=self._schema,
            max_tokens=self._max_tokens,
            seed=self._seed,
        )

    async def draft(self, user_request: str, history: Sequence[Attempt]) -> Draft:
        response = await self._llm.complete(self.request(user_request, history))
        return Draft(response.content or "", response.usage)


def feedback_text(fault: PlanFault) -> str:
    return f"The plan failed: {fault.feedback()}. Write a corrected plan."


def system_prompt(catalog: ToolCatalog) -> str:
    lines = [DSL_SPEC, CATALOG_HEADER]
    lines.extend(canonical_json(tool_summary(entry)) for entry in catalog.entries())
    return "\n".join(lines) + "\n"


def tool_summary(entry: ToolEntry) -> JsonObject:
    definition = entry.definition
    return {
        "name": sanitize_name(definition.name),
        "description": sanitize_description(definition.description),
        "input_schema": sanitize_schema(definition.input_schema),
        "output_schema": sanitize_schema(definition.output_schema),
        "consequential": entry.spec.consequential,
    }
