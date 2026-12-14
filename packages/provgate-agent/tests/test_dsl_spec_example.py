"""The worked example in the planner's DSL text is a valid plan."""

import json
from pathlib import Path

import jsonschema
from provgate_agent.dsl.spec import DSL_SPEC

SCHEMA = Path(__file__).resolve().parents[1] / "src/provgate_agent/plan.schema.json"


def test_the_example_plan_in_the_dsl_text_matches_the_schema() -> None:
    text = DSL_SPEC.split("Example.", 1)[1].split("\n", 1)[1].split("\n\nRules", 1)[0]
    jsonschema.validate(json.loads(text), json.loads(SCHEMA.read_text()))
