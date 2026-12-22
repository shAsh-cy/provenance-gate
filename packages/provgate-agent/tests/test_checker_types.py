"""Static types of arguments: literal lists, unions, numbers and enums in tool schemas."""

import pytest
from mcp_relay.types import ToolDef
from provgate.config import ToolSpec
from provgate.errors import ErrorCode
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.checker import CheckLimits, PlanChecker
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.errors import StaticCheckError

SOURCE = {
    "name": {"type": "string"},
    "maybe": {"type": ["string", "null"]},
    "count": {"type": "integer"},
    "level": {"type": "string", "enum": ["low", "high"]},
}
SINK = {
    "text": {"type": "string"},
    "amount": {"type": "number"},
    "level": {"type": "string", "enum": ["low", "high", "urgent"]},
}


def _object(properties):
    return {"type": "object", "properties": properties, "additionalProperties": False}


@pytest.fixture
def check_type():
    """None when ``value`` may be the sink's argument ``name``, else the checker's error."""
    spec = ToolSpec(consequential=False)
    signatures = [
        ToolDef("source", "", _object({}), _object(SOURCE)),
        ToolDef("sink", "", _object(SINK)),
    ]
    checker = PlanChecker(ToolCatalog(signatures, {"source": spec, "sink": spec}), CheckLimits())

    def run(name, value):
        body = [
            {"op": "call", "id": "s", "tool": "source", "args": {}},
            {"op": "let", "id": "names", "value": {"lit": ["bob", 7]}},
            {"op": "call", "id": "out", "tool": "sink", "args": {name: value}},
            {"op": "answer", "template": "done"},
        ]
        try:
            checker.check(PlanLoader().load({"version": 1, "body": body}))
        except StaticCheckError as error:
            return error.code, error.node_path
        return None

    return run


@pytest.mark.parametrize(
    ("name", "value", "accepted"),
    [
        ("text", {"ref": "names", "path": [0]}, True),
        ("text", {"ref": "names", "path": [1]}, False),  # the literal there is a number
        ("text", {"ref": "names", "path": [2]}, False),  # past the end of the literal
        ("text", {"ref": "s", "path": ["maybe"]}, False),  # may be null
        ("amount", {"ref": "s", "path": ["count"]}, True),  # an integer is a number
        ("amount", {"ref": "s", "path": ["name"]}, False),
        ("level", {"ref": "s", "path": ["level"]}, True),  # every value is allowed
        ("level", {"ref": "s", "path": ["name"]}, False),  # any string is not
    ],
)
def test_the_type_of_a_reference_must_fit_the_parameter(check_type, name, value, accepted):
    refused = (ErrorCode.PLAN_TYPE_MISMATCH, f"/body/2/args/{name}")
    assert check_type(name, value) == (None if accepted else refused)
