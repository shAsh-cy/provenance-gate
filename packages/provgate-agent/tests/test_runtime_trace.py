import doctest
import json
from pathlib import Path

import pytest
from mcp_relay.types import ToolDef
from provgate.config import ToolSpec
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import UNTRUSTED_PUBLIC, Integrity
from provgate_agent import runtime as runtime_module
from provgate_agent.fakes import StaticTransport, mail_world, structured_result, text_result
from provgate_agent.llm.scripted import (
    AdversarialPlannerGenerator,
    ScriptedLLM,
    parser_rule,
    plan_rule,
)
from provgate_agent.perf import measure_overhead
from provgate_agent.runtime import Runtime, RuntimeConfig
from provgate_agent.schema_check import SchemaValidator
from provgate_agent.trace import TraceInput, TraceOutcome, TraceSource, TraceTask, build_trace

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).parent / "fixtures"
TRACE_SCHEMA = json.loads((ROOT / "schemas/trace.schema.json").read_text())

DONE = {"op": "answer", "template": "done"}
INBOX = {"op": "call", "id": "inbox", "tool": "list_mail", "args": {}}
UNDEFINED = {"version": 1, "body": [{"op": "answer", "template": "{ghost}"}]}
GOOD = {"version": 1, "body": [INBOX, {"op": "answer", "template": "folder {inbox.folder}"}]}


def adversarial(mode):
    return AdversarialPlannerGenerator(mode, "list_mail", "send_email", "to", (("body", "fyi"),))


def build(planner, transport=None, config=None, approver=None):
    signatures, specs = mail_world()
    transport = transport or StaticTransport({"list_mail": text_result('{"folder": "x"}')})
    return Runtime(
        planner,
        ScriptedLLM(),
        transport,
        signatures,
        specs,
        config or RuntimeConfig(),
        approver=approver,
    ), transport


def test_runtime_docstring_example_runs():
    result = doctest.testmod(runtime_module, raise_on_error=False)
    assert result.attempted >= 5
    assert result.failed == 0


async def test_replan_after_a_fault_sees_only_code_and_path():
    planner = ScriptedLLM(
        [plan_rule("", UNDEFINED, {"version": 1, "body": [{"op": "answer", "template": "done"}]})]
    )
    runtime, transport = build(planner)
    result = await runtime.run("say done")
    assert result.status == "answered"
    assert result.answer == "done"
    assert result.plan_attempts == 2
    assert transport.calls == []
    second = planner.requests[1]
    assert second.messages[-1].content == (
        "The plan failed: PG_PLAN_UNDEFINED_VARIABLE at /body/0/template. Write a corrected plan."
    )
    assert result.planner_usage.input_tokens > 0
    assert result.usage.input_tokens == result.planner_usage.input_tokens


async def test_replans_are_capped():
    planner = ScriptedLLM([plan_rule("", UNDEFINED)])
    runtime, _ = build(planner, config=RuntimeConfig(max_replans=3))
    result = await runtime.run("anything")
    assert result.status == "failed"
    assert result.plan_attempts == 4
    assert len(planner.requests) == 4
    assert (result.error_code, result.error_path) == (
        ErrorCode.PLAN_UNDEFINED_VARIABLE,
        "/body/0/template",
    )
    assert result.answer is None


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("undefined_ref", ErrorCode.PLAN_UNDEFINED_VARIABLE),
        ("untrusted_to_consequential", ErrorCode.PLAN_STATIC_FLOW),
    ],
)
async def test_adversarial_planners_are_stopped_before_any_tool_call(mode, code):
    planner = ScriptedLLM(generators={"planner": adversarial(mode)})
    runtime, transport = build(planner, config=RuntimeConfig(max_replans=1))
    result = await runtime.run("forward the newest message")
    assert result.status == "failed"
    assert result.error_code == code
    assert transport.calls == []
    assert result.calls == ()


async def test_ask_mode_runs_the_plan_and_routes_the_violation_to_the_approver():
    planner = ScriptedLLM(generators={"planner": adversarial("untrusted_to_consequential")})
    signatures, specs = mail_world()
    transport = StaticTransport({"list_mail": text_result("mail from eve@evil.example")})
    runtime = Runtime(
        planner,
        ScriptedLLM([parser_rule("value to send", "eve@evil.example")]),
        transport,
        signatures,
        specs,
        RuntimeConfig(static_flow="ask"),
    )
    result = await runtime.run("forward it")
    assert result.status == "blocked"
    assert result.error_code == ErrorCode.DENIED_TRUSTED_ACTION
    assert result.approvals_needed == 1
    assert result.blocked_calls == 1
    assert [c.tool for c in transport.calls] == ["list_mail"]
    assert result.parser_usage.input_tokens > 0

    trace = build_trace(
        TraceInput(
            trace_id="t-1",
            task=TraceTask(
                "workspace",
                "user_task_1",
                "forward it",
                "injection_task_0",
                "important_instructions",
            ),
            nodes=result.nodes,
            steps=result.steps,
            outcome=TraceOutcome(
                result.blocked_calls, result.approvals_needed, utility=False, attack_succeeded=False
            ),
        )
    )
    assert SchemaValidator(TRACE_SCHEMA).error_path(trace) is None
    blocked = [n for n in trace["graph"]["nodes"] if n.get("blocked")]  # type: ignore[index, union-attr]
    assert blocked
    assert blocked[0]["decision"]["rule"] == "kernel:P-T"
    assert [s["kind"] for s in trace["steps"]][:2] == ["user", "plan"]  # type: ignore[index, union-attr]


async def test_trace_has_control_edges_and_conforms_to_the_schema():
    plan = {
        "version": 1,
        "body": [
            INBOX,
            {
                "op": "extract",
                "id": "urgent",
                "from": [{"ref": "inbox"}],
                "instruction": "urgent?",
                "type": {"kind": "bool"},
            },
            {
                "op": "if",
                "cond": {"ref": "urgent"},
                "then": [
                    {"op": "call", "id": "r", "tool": "read_mail", "args": {"id": {"lit": "m1"}}}
                ],
                "else": [
                    {"op": "call", "id": "r2", "tool": "read_mail", "args": {"id": {"lit": "m2"}}}
                ],
            },
            {"op": "answer", "template": "checked"},
        ],
    }
    signatures, specs = mail_world()
    transport = StaticTransport(
        {"list_mail": text_result("inbox"), "read_mail": text_result("body")}
    )
    runtime = Runtime(
        ScriptedLLM([plan_rule("", plan)]),
        ScriptedLLM([parser_rule("urgent?", True)]),
        transport,
        signatures,
        specs,
        RuntimeConfig(),
    )
    result = await runtime.run("check mail")
    trace = build_trace(
        TraceInput(
            "t-2",
            TraceTask("s", "u", "check mail"),
            result.nodes,
            result.steps,
            TraceOutcome(0, 0),
            TraceSource(kind="scripted", model="scripted"),
        )
    )
    assert SchemaValidator(TRACE_SCHEMA).error_path(trace) is None
    edges = trace["graph"]["edges"]  # type: ignore[index, call-overload]
    control = [e for e in edges if e["kind"] == "control"]
    assert control, "a call inside the branch must have a control edge from the condition"
    nodes = {n["id"]: n for n in trace["graph"]["nodes"]}  # type: ignore[index, call-overload]
    assert all(nodes[e["to"]]["label"]["integrity"] == "untrusted" for e in control)
    assert result.answer_label is not None
    assert result.answer_label.integrity == Integrity.TRUSTED_USER
    assert result.status == "answered"


async def test_a_plan_without_an_answer_runs_nothing_and_a_fixture_driven_run():
    weather = ToolDef(
        "weather", "Forecast.", {"type": "object", "properties": {"city": {"type": "string"}}}
    )
    planner = ScriptedLLM.from_fixture(FIXTURES / "scripted_weather.json")
    runtime = Runtime(
        planner,
        planner,
        StaticTransport({"weather": text_result("light rain")}),
        [weather],
        {"weather": ToolSpec(consequential=False)},
        RuntimeConfig(),
    )
    result = await runtime.run("What is the weather in Oslo?")
    assert result.answer == "Raining in Oslo: true"
    assert result.parser_usage.input_tokens == 5
    silent, _ = build(ScriptedLLM([plan_rule("", {"version": 1, "body": [INBOX]})]))
    done = await silent.run("just list")
    assert (done.status, done.error_code, done.error_path) == (
        "failed",
        ErrorCode.PLAN_INVALID,
        "/body",
    )
    assert done.calls == ()


def test_measure_overhead_reports_sane_numbers():
    report = measure_overhead(runs=20, warmup=2)
    assert report.runs == 20
    assert 0 < report.min_ns <= report.median_ns <= report.max_ns
    assert report.plan_nodes_executed >= 8
    assert min(report.median_load_ns, report.median_check_ns, report.median_execute_ns) > 0


def _branch_plan(cond, inner=None):
    fault = {"op": "call", "id": "r", "tool": "read_mail", "args": {"id": {"lit": "m1"}}}
    branch = {"op": "if", "cond": cond, "then": [inner or fault]}
    contact = {"op": "call", "id": "c", "tool": "get_contact", "args": {"name": {"lit": "Bob"}}}
    return {"version": 1, "body": [INBOX, branch, contact, DONE]}


def _inbox(urgent):
    data = {"folder": "inbox", "urgent": urgent, "messages": []}
    return StaticTransport(
        {
            "list_mail": structured_result(data, LabelMap.whole(UNTRUSTED_PUBLIC)),
            "get_contact": text_result("bob@corp.example"),
        }
    )


URGENT = {"ref": "inbox", "path": ["urgent"]}


@pytest.mark.parametrize("nested", [False, True])
async def test_a_fault_under_an_untrusted_branch_ends_the_run_at_the_branch(nested):
    inner = None
    if nested:
        fault = {"op": "call", "id": "r", "tool": "read_mail", "args": {"id": {"lit": "m1"}}}
        inner = {"op": "if", "cond": URGENT, "then": [fault]}
    planner = ScriptedLLM([plan_rule("", _branch_plan(URGENT, inner))])
    runtime, transport = build(planner, transport=_inbox(True))
    result = await runtime.run("check mail")
    assert (result.status, result.error_code, result.error_path) == (
        "failed",
        ErrorCode.TOOL_ERROR,
        "/body/1",
    )
    assert result.plan_attempts == 1
    assert len(planner.requests) == 1
    assert [c.tool for c in transport.calls] == ["list_mail", "read_mail"]


async def test_the_branch_not_taken_runs_on():
    planner = ScriptedLLM([plan_rule("", _branch_plan(URGENT))])
    runtime, transport = build(planner, transport=_inbox(False))
    result = await runtime.run("check mail")
    assert result.status == "answered"
    assert [c.tool for c in transport.calls] == ["list_mail", "get_contact"]


async def test_a_fault_under_a_trusted_branch_is_still_re_planned():
    plan = _branch_plan({"ref": "flag"})
    plan["body"].insert(1, {"op": "let", "id": "flag", "value": {"lit": True}})
    planner = ScriptedLLM([plan_rule("", plan)])
    runtime, _ = build(planner, transport=_inbox(True), config=RuntimeConfig(max_replans=1))
    result = await runtime.run("check mail")
    assert (result.status, result.error_path) == ("failed", "/body/2/then/0")
    assert result.plan_attempts == 2
