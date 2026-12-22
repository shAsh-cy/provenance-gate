"""Plan loading and validation against the plan JSON Schema.

Responsibility: read the copy of ``schemas/plan.schema.json`` shipped in the
package, compile it once, and turn planner output (text or JSON) into a typed
:class:`~provgate_agent.dsl.ast.Plan`, failing with ``PLAN_INVALID`` and a node
path. It must not perform the static checks that depend on tools; those live in
:mod:`provgate_agent.dsl.checker`.
"""

from __future__ import annotations

import json
from importlib import resources

from provgate.canonical import JsonObject, JsonValue
from provgate.errors import ErrorCode

from provgate_agent.dsl.ast import Plan, build_plan
from provgate_agent.errors import StaticCheckError, pointer
from provgate_agent.model_json import UnreadableJSONError, read_json
from provgate_agent.schema_check import SchemaValidator

SCHEMA_RESOURCE = "plan.schema.json"


def plan_schema() -> JsonObject:
    """The plan JSON Schema as shipped in the package."""
    text = resources.files("provgate_agent").joinpath(SCHEMA_RESOURCE).read_text("utf-8")
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


class PlanLoader:
    """Parses and schema-validates plans. Build one per runtime and reuse it."""

    def __init__(self) -> None:
        self._validator = SchemaValidator(plan_schema())

    def load_text(self, text: str) -> Plan:
        """Parse planner output. A fenced code block around the JSON is accepted."""
        try:
            document: JsonValue = read_json(_strip_fence(text))
        except UnreadableJSONError as exc:
            raise StaticCheckError(ErrorCode.PLAN_INVALID, pointer()) from exc
        return self.load(document)

    def load(self, document: JsonValue) -> Plan:
        error = self._validator.error_path(document)
        if error is not None:
            raise StaticCheckError(ErrorCode.PLAN_INVALID, pointer(*error))
        assert isinstance(document, dict)
        return build_plan(document)


def _strip_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines)
