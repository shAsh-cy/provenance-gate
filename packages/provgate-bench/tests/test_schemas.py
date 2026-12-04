"""The committed JSON Schemas are valid, and every generated web data file conforms."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[3]
SCHEMAS = ROOT / "schemas"
DATA = ROOT / "web" / "public" / "data"
FILE_SCHEMA = {
    "scenarios.json": "scenarios",
    "bench.json": "bench",
    "perf.json": "perf",
    "evidence.json": "evidence",
    "audit-sample.json": "audit-sample",
}


def _registry() -> Registry:
    resources = []
    for path in SCHEMAS.glob("*.schema.json"):
        schema = json.loads(path.read_text())
        resource = Resource.from_contents(schema)
        resources += [(schema["$id"], resource), (path.name, resource)]
    return Registry().with_resources(resources)


@pytest.mark.parametrize("path", sorted(SCHEMAS.glob("*.schema.json")), ids=lambda p: p.name)
def test_schema_is_valid(path: Path) -> None:
    Draft202012Validator.check_schema(json.loads(path.read_text()))


@pytest.mark.parametrize("name", sorted(FILE_SCHEMA))
def test_web_data_conforms(name: str) -> None:
    path = DATA / name
    if not path.exists():
        pytest.skip(f"{name} not generated yet")
    schema = json.loads((SCHEMAS / f"{FILE_SCHEMA[name]}.schema.json").read_text())
    validator = Draft202012Validator(schema, registry=_registry())
    errors = sorted(validator.iter_errors(json.loads(path.read_text())), key=str)
    assert not errors, errors[:3]


def test_sample_plan_conforms() -> None:
    plan = {
        "version": 1,
        "body": [
            {"op": "call", "id": "inbox", "tool": "read_inbox", "args": {}},
            {
                "op": "extract",
                "id": "amount",
                "from": [{"ref": "inbox"}],
                "instruction": "the amount",
                "type": {"kind": "int", "min": 0, "max": 10000},
            },
            {"op": "if", "cond": {"ref": "ok"}, "then": [], "else": []},
            {
                "op": "for_each",
                "var": "m",
                "over": {"ref": "inbox"},
                "max_iterations": 10,
                "body": [],
            },
            {"op": "answer", "template": "Amount: {amount}"},
        ],
    }
    schema = json.loads((SCHEMAS / "plan.schema.json").read_text())
    assert not list(Draft202012Validator(schema).iter_errors(plan))
    plan["body"].append({"op": "eval", "code": "x"})
    assert list(Draft202012Validator(schema).iter_errors(plan))
