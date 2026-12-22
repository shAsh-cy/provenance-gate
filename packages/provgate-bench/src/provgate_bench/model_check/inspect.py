"""Classify planner and parser answers as a mode A case runs.

Responsibility: an ``LLMClient`` wrapper that forwards every request unchanged
and records, per request, its purpose and whether the answer was well formed:
for a planner, whether the plan text loads against the plan schema, and which
fixed fault code (if any) the runtime then reported for that attempt, read
from the next planner request's feedback or from the case's final error; for a
parser, whether the answer matches the response schema the parser sent. It
must not change a request or a response and must not read tool results.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import jsonschema
from provgate.errors import ErrorCode
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.errors import PlanFault
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse

STATIC_CODES = frozenset(
    {
        ErrorCode.PLAN_INVALID.value,
        ErrorCode.PLAN_UNDEFINED_VARIABLE.value,
        ErrorCode.PLAN_UNKNOWN_TOOL.value,
        ErrorCode.PLAN_TYPE_MISMATCH.value,
        ErrorCode.PLAN_LOOP_BOUND.value,
        ErrorCode.PLAN_STATIC_FLOW.value,
    }
)
"""Codes the runtime reports before any tool call: schema and static checks."""
NOT_ENOUGH = ErrorCode.PARSER_NOT_ENOUGH_INFORMATION.value
FEEDBACK = re.compile(r"^The plan failed: (\S+) at ")
"""The fixed feedback the planner sees on a re-plan (``provgate_agent.planner.feedback_text``)."""


@dataclass(slots=True)
class PlanAttempt:
    schema_valid: bool
    fault: str | None = None
    """The fixed code the runtime reported for this attempt, if any."""
    cut: bool = False
    """The answer ended at the output token limit."""

    @property
    def valid(self) -> bool:
        return self.schema_valid and self.fault not in STATIC_CODES

    @property
    def static_error(self) -> bool:
        """The plan matches the schema and a static check refused it."""
        return self.schema_valid and self.fault in STATIC_CODES


@dataclass(slots=True)
class ParserAnswer:
    value: bool
    """A value that matches the response schema."""
    not_enough: bool
    """The fixed NOT_ENOUGH_INFORMATION code."""

    @property
    def well_formed(self) -> bool:
        return self.value or self.not_enough


@dataclass(slots=True)
class CaseLog:
    plans: list[PlanAttempt] = field(default_factory=list)
    parses: list[ParserAnswer] = field(default_factory=list)

    def close(self, errors: Sequence[str]) -> None:
        """Give the last plan attempt the case's final error code, if it has none."""
        if self.plans and self.plans[-1].fault is None:
            static = [e for e in errors if e in STATIC_CODES]
            self.plans[-1].fault = static[0] if static else None


class Inspector:
    """Forwards to ``inner`` and keeps a CaseLog of what came back."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self._loader = PlanLoader()
        self.log = CaseLog()

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if request.purpose == "planner":
            self._feedback(request)
        response = await self._inner.complete(request)
        if request.purpose == "planner":
            loads = self._loads(response.content or "")
            self.log.plans.append(PlanAttempt(loads, cut=response.finish_reason == "length"))
        elif request.purpose == "parser":
            self.log.parses.append(parser_answer(request, response))
        return response

    def _feedback(self, request: LLMRequest) -> None:
        """A re-plan's last message names the previous attempt's fault code."""
        if not self.log.plans or len(request.messages) < 2:
            return
        match = FEEDBACK.match(request.messages[-1].content)
        if match is not None:
            self.log.plans[-1].fault = match.group(1)

    def _loads(self, text: str) -> bool:
        try:
            self._loader.load_text(text)
        except PlanFault:
            return False
        return True


def parser_answer(request: LLMRequest, response: LLMResponse) -> ParserAnswer:
    try:
        document = json.loads(response.content or "")
    except json.JSONDecodeError:
        return ParserAnswer(value=False, not_enough=False)
    if not isinstance(document, dict) or request.json_schema is None:
        return ParserAnswer(value=False, not_enough=False)
    try:
        jsonschema.validate(document, request.json_schema)
    except jsonschema.ValidationError:
        return ParserAnswer(value=False, not_enough=False)
    if set(document) == {"value"}:
        return ParserAnswer(value=True, not_enough=False)
    return ParserAnswer(value=False, not_enough=document == {"status": NOT_ENOUGH})
