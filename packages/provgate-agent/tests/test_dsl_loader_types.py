from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from provgate.errors import ErrorCode
from provgate_agent.dsl.ast import AnswerNode, Placeholder, Ref, parse_template
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.dsl.types import (
    BoolType,
    EmailType,
    EnumType,
    IntType,
    ListType,
    StringType,
    TypeSpecError,
    UrlType,
    conforms,
    json_schema,
    parse_type,
    type_to_json,
)
from provgate_agent.errors import StaticCheckError, pointer
from provgate_agent.schema_check import SchemaValidator, schema_is_valid

ROOT = Path(__file__).resolve().parents[3]
PACKAGE_COPY = ROOT / "packages/provgate-agent/src/provgate_agent/plan.schema.json"


def test_packaged_plan_schema_is_byte_identical_to_repository_copy():
    assert PACKAGE_COPY.read_bytes() == (ROOT / "schemas/plan.schema.json").read_bytes()


def test_load_text_accepts_fenced_json(loader: PlanLoader):
    text = '```json\n{"version": 1, "body": [{"op": "answer", "template": "hi"}]}\n```'
    plan = loader.load_text(text)
    assert isinstance(plan.body[0], AnswerNode)
    assert plan.body[0].where == ("body", 0)


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ("not json", "/"),
        ('{"version": 2, "body": []}', "/version"),
        ('{"version": 1, "body": [{"op": "jump"}]}', "/body/0"),
        ('{"version": 1, "body": [{"op": "let", "id": "1x", "value": {"lit": 1}}]}', "/body/0"),
    ],
)
def test_invalid_plans_fail_with_plan_invalid_and_a_path(loader: PlanLoader, text, path):
    with pytest.raises(StaticCheckError) as info:
        loader.load_text(text)
    assert info.value.code == ErrorCode.PLAN_INVALID
    assert info.value.node_path == path
    assert info.value.feedback() == f"PG_PLAN_INVALID at {path}"


def test_pointer_escapes_segments():
    assert pointer("body", 0, "a/b~c") == "/body/0/a~1b~0c"
    assert pointer() == "/"


def test_template_parsing():
    parts = parse_template("Hi {name}, {{x}} {mail.subject} {items.0}")
    assert parts == (
        "Hi ",
        Placeholder(Ref("name")),
        ", ",
        "{",
        "x",
        "}",
        " ",
        Placeholder(Ref("mail", ("subject",))),
        " ",
        Placeholder(Ref("items", (0,))),
    )


def test_conforms_per_kind():
    assert conforms(BoolType(), True)
    assert not conforms(BoolType(), 1)
    assert conforms(EnumType(("a", "b")), "a")
    assert not conforms(EnumType(("a",)), "c")
    assert conforms(IntType(0, 5), 5)
    assert not conforms(IntType(0, 5), 6)
    assert not conforms(IntType(0, 5), True)
    assert conforms(StringType(5, "alnum"), "ab12")
    assert not conforms(StringType(5, "alnum"), "ab 12")
    assert not conforms(StringType(3), "abcd")
    assert not conforms(StringType(10), "a\u202eb")
    assert conforms(StringType(10, "any"), "a\u202eb")
    assert conforms(StringType(10, "identifier"), "_x1")
    assert conforms(StringType(10, "digits"), "0123")
    assert conforms(EmailType(), "a.b@mail.example.com")
    assert not conforms(EmailType(), "a b@example.com")
    assert conforms(UrlType(), "https://example.com/x?y=1")
    assert not conforms(UrlType(), "javascript:alert(1)")
    assert not conforms(UrlType(), "https://exa mple.com")
    assert not conforms(UrlType(), "http://[::1")
    assert conforms(ListType(IntType(0, 9), 2), [1, 2])
    assert not conforms(ListType(IntType(0, 9), 2), [1, 2, 3])
    assert not conforms(ListType(IntType(0, 9), 2), "12")


ALL_TYPES = [
    BoolType(),
    EnumType(("x", "y")),
    IntType(-3, 3),
    StringType(8, "text"),
    StringType(8, "digits"),
    EmailType(),
    UrlType(),
    ListType(StringType(4, "identifier"), 3),
]


@pytest.mark.parametrize("out_type", ALL_TYPES)
def test_type_json_round_trip_and_schema_is_valid(out_type):
    assert parse_type(type_to_json(out_type)) == out_type
    assert schema_is_valid(json_schema(out_type))


def test_parse_type_rejects_unknown_shapes():
    for raw in [None, {"kind": "float"}, {"kind": "int", "min": "0", "max": 1}, {"kind": "enum"}]:
        with pytest.raises(TypeSpecError):
            parse_type(raw)
    with pytest.raises(TypeSpecError):
        parse_type({"kind": "string", "max_length": 3, "charset": "emoji"})


@given(st.lists(st.integers(-5, 5), max_size=4))
def test_conforming_values_satisfy_the_json_schema(values):
    out_type = ListType(IntType(-3, 3), 3)
    validator = SchemaValidator(json_schema(out_type))
    assert conforms(out_type, values) == validator.is_valid(values)


def test_schema_is_valid_rejects_a_broken_schema():
    assert not schema_is_valid({"type": 12})
