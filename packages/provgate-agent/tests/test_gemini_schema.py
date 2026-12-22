"""The rewriting of a JSON Schema into the subset Gemini documents as enforced."""

import json

import pytest
from provgate_agent.dsl.schema import plan_schema
from provgate_agent.dsl.types import IntType
from provgate_agent.llm.gemini import gemini_schema
from provgate_agent.parser import response_schema
from provgate_agent.plan_output import plan_output_schema
from provgate_agent.schema_check import SchemaValidator, schema_is_valid

DOCUMENTED = {
    "$defs", "$ref", "additionalProperties", "anyOf", "description", "enum", "format",
    "items", "properties", "required", "title", "type",
}  # fmt: skip


def nodes(schema):
    """The schema and every schema inside it; names of properties and definitions are not."""
    yield schema
    for key, value in schema.items():
        if key in ("properties", "$defs"):
            children = list(value.values())
        elif key == "anyOf":
            children = value
        else:
            children = [value] if isinstance(value, dict) else []
        for child in children:
            yield from nodes(child)


def test_only_documented_keywords_and_no_union_beside_a_type(catalog):
    schema = gemini_schema(plan_output_schema(catalog))
    assert schema_is_valid(schema)
    for node in nodes(schema):
        assert set(node) <= DOCUMENTED
        assert not {"anyOf", "type"} <= set(node), "the API ignores such a union"
        assert isinstance(node.get("type", ""), str)


PLAN = {
    "version": 1,
    "body": [
        {"op": "call", "id": "a", "tool": "send_email", "args": {"to": {"lit": ["x", 1, None]}}},
        {"op": "let", "id": "b", "value": {"ref": "a", "path": ["k", 0]}},
        {
            "op": "extract",
            "id": "c",
            "from": [{"ref": "a"}],
            "instruction": "i",
            "type": {"kind": "list", "items": {"kind": "int", "min": 0, "max": 9}, "max_items": 3},
        },
        {"op": "if", "cond": {"ref": "c"}, "then": [{"op": "answer", "template": "t"}]},
    ],
}


def test_plans_stay_expressible_and_wrong_ones_stay_out(catalog):
    schema = SchemaValidator(gemini_schema(plan_output_schema(catalog)))
    assert SchemaValidator(plan_schema()).is_valid(PLAN)
    assert schema.is_valid(PLAN)
    for change in (
        {"tool": "delete_everything"},
        {"op": "run"},
        {"args": {"to": "bare"}},
        {"extra": 1},
    ):
        body = [{**PLAN["body"][0], **change}, *PLAN["body"][1:]]
        assert not schema.is_valid({"version": 1, "body": body}), change


def test_a_list_type_does_not_require_itself(catalog):
    kinds = gemini_schema(plan_output_schema(catalog))["$defs"]["type"]["anyOf"]
    lists = next(k for k in kinds if "items" in k["properties"])
    assert "#/$defs/type" not in json.dumps(lists)


@pytest.mark.parametrize("answer", [{"value": 2}, {"status": "NOT_ENOUGH_INFORMATION"}])
def test_parser_replies_survive(answer):
    schema = gemini_schema(response_schema(IntType(1, 3)))
    assert SchemaValidator(schema).is_valid(answer)
    assert not SchemaValidator(schema).is_valid({"value": "two"})
