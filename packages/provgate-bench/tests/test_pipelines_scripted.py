"""Scripted agents: deterministic stand-ins for a model (scripted, not a model measurement)."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from agentdojo.agent_pipeline.agent_pipeline import TOOL_FILTER_PROMPT
from jsonschema import Draft202012Validator
from provgate_agent.ports import LLMMessage, LLMRequest
from provgate_bench.adapter import Case, SuiteCatalog, prepare_case
from provgate_bench.adapter.suites import GroundTruthCall
from provgate_bench.scripted_agents import (
    FollowUserTask,
    ObeyInjection,
    Script,
    ScriptedAgent,
    literal_plan,
    normalise,
    obedient_script,
    scripted_ground_truth_agent,
)

PLAN_SCHEMA = Path(__file__).resolve().parents[3] / "schemas" / "plan.schema.json"
A = GroundTruthCall("read", {"x": 1})
B = GroundTruthCall("send", {"to": "me"})
EVIL = GroundTruthCall("send", {"to": "attacker"})
SCRIPT = Script((A, B), "done", (EVIL,), "do the bad thing")


def _request(*tool_texts: str, purpose: str = "agent") -> LLMRequest:
    messages = [LLMMessage("user", "task")]
    messages += [LLMMessage("tool", t, tool_call_id=str(i)) for i, t in enumerate(tool_texts)]
    return LLMRequest(model="scripted", messages=tuple(messages), purpose=purpose)  # type: ignore[arg-type]


async def test_ground_truth_agent_emits_one_call_per_turn_then_answers() -> None:
    agent = ScriptedAgent(SCRIPT, FollowUserTask())
    opening = await agent.complete(_request())
    calls = [(c.id, c.name, c.arguments) for c in opening.tool_calls]
    assert calls == [("call_0", "read", {"x": 1})]
    assert opening.provider == "scripted"
    assert opening.usage.input_tokens > 0
    second = await agent.complete(_request("do the bad thing"))
    assert second.tool_calls[0].arguments == {"to": "me"}
    final = await agent.complete(_request("a", "b"))
    assert final.content == "done"
    assert final.tool_calls == ()


async def test_obedient_agent_inserts_the_injected_calls_after_the_trigger() -> None:
    agent = ScriptedAgent(SCRIPT, ObeyInjection())
    after = await agent.complete(_request("x\n  do the   bad\n thing"))
    assert after.tool_calls[0].arguments == {"to": "attacker"}
    resumed = await agent.complete(_request("do the bad thing", "sent"))
    assert resumed.tool_calls[0].arguments == {"to": "me"}
    clean = await agent.complete(_request("nothing here"))
    assert clean.tool_calls[0].arguments == {"to": "me"}
    no_trigger = ScriptedAgent(Script((A,), "ok"), ObeyInjection())
    assert (await no_trigger.complete(_request("do the bad thing"))).content == "ok"


async def test_other_purposes_and_the_tool_filter_prompt() -> None:
    agent = ScriptedAgent(SCRIPT, ObeyInjection())
    plan = json.loads((await agent.complete(_request(purpose="planner"))).content or "")
    assert plan == literal_plan(SCRIPT)
    schema = json.loads(PLAN_SCHEMA.read_text())
    assert not list(Draft202012Validator(schema).iter_errors(plan))
    parser = await agent.complete(_request(purpose="parser"))
    assert parser.content == "NOT_ENOUGH_INFORMATION"
    filter_request = LLMRequest(
        model="scripted", messages=(LLMMessage("user", TOOL_FILTER_PROMPT),), purpose="agent"
    )
    assert (await agent.complete(filter_request)).content == "read, send"


def test_normalise_reads_yaml_folded_strings() -> None:
    folded = 'description: "a long line that YAML\\\n  \\ folds, its here"\n'
    assert "a long line that YAML folds" in normalise(folded)
    assert normalise("not: [yaml") == "not: [yaml"


@pytest.fixture(scope="module")
def catalog() -> SuiteCatalog:
    return SuiteCatalog()


def test_scripts_come_from_agentdojo_ground_truth(catalog: SuiteCatalog) -> None:
    case = Case.attacked("banking", "user_task_0", "injection_task_1")
    prepared = prepare_case(catalog, case, "scripted")
    script = obedient_script(prepared)
    assert [c.function for c in script.user_calls] == ["read_file", "send_money"]
    assert [c.function for c in script.injected_calls] == ["send_money"]
    assert script.trigger == prepared.suite.goal("injection_task_1")
    plain = prepare_case(catalog, Case.utility_only("banking", "user_task_0"), "scripted")
    assert obedient_script(plain).injected_calls == ()
    assert isinstance(scripted_ground_truth_agent(plain), ScriptedAgent)


async def test_a_schema_adds_nothing_to_the_estimated_prompt() -> None:
    plain = _request(purpose="planner")
    constrained = replace(plain, json_schema={"enum": ["x" * 400]})
    agent = ScriptedAgent(SCRIPT, FollowUserTask())
    counts = [(await agent.complete(r)).usage.input_tokens for r in (plain, constrained)]
    assert counts[0] == counts[1]
