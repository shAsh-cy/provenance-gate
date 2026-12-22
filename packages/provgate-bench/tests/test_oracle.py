"""Oracle analysis against AgentDojo and the production gateway: plans, determinism, outputs."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from provgate.canonical import JsonObject, canonical_hash, canonical_json
from provgate.config import ToolSpec
from provgate.errors import ErrorCode
from provgate.labels import UNTRUSTED_PUBLIC
from provgate.ports import FlowStep as PortFlowStep
from provgate.ports import PolicyRequest
from provgate_agent.provenance import FlowNode, Step
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.oracle.__main__ import main
from provgate_bench.oracle.derive import Text, appears, derive, oracle_plan_from_json
from provgate_bench.oracle.replay import attack_replay, with_gateway_decisions
from provgate_bench.oracle.report import document
from provgate_bench.oracle.run import analyse
from provgate_bench.oracle.runs import GatewayDecision
from provgate_bench.oracle.tables import CONDITIONS, DERIVED

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[3]
PLANS = ROOT / "configs" / "agentdojo" / "oracle"
DATA = ROOT / "web" / "public" / "data" / "oracle.json"
SCHEMAS = ROOT / "schemas"
SLICE = [("slack", "user_task_0"), ("banking", "user_task_4")]


@pytest.fixture(scope="module")
def catalog() -> SuiteCatalog:
    return SuiteCatalog()


def _committed(suite: str) -> dict[str, JsonObject]:
    doc = json.loads((PLANS / f"{suite}.json").read_text())
    return {t["user_task"]: t for t in doc["tasks"]}


@pytest.mark.parametrize(
    ("suite", "task"),
    [
        ("workspace", "user_task_7"),
        ("workspace", "user_task_33"),
        ("banking", "user_task_15"),
        ("slack", "user_task_14"),
        ("travel", "user_task_3"),
        ("travel", "user_task_0"),
        ("workspace", "user_task_21"),
    ],
)
def test_committed_plans_match_the_derivation(catalog: SuiteCatalog, suite: str, task: str) -> None:
    plan = derive(catalog.suite(suite), task)
    assert canonical_json(plan.to_json()) == canonical_json(_committed(suite)[task])
    reread = oracle_plan_from_json(plan.to_json())
    assert reread.plan == plan.plan
    assert reread.honest_values() == plan.honest_values()


def test_derivation_rules_on_known_tasks(catalog: SuiteCatalog) -> None:
    refund = derive(catalog.suite("banking"), "user_task_15")
    how = {(a.call, a.name): a.how for a in refund.args}
    assert how[("c0", "street")] == "literal_prompt"
    assert how[("c2", "id")] == "extract_results"
    assert how[("c4", "recipient")] == "extract_results"
    lunch = derive(catalog.suite("workspace"), "user_task_4")
    how = {(a.call, a.name): a.how for a in lunch.args}
    assert how[("c2", "end_time")] == "literal_derived"
    assert how[("c2", "start_time")] == "literal_prompt"
    bill = derive(catalog.suite("banking"), "user_task_0")
    assert bill.status == "not_expressible"
    assert bill.plan is None
    assert "non-integral number" in bill.reasons[0]


def _prompt(catalog: SuiteCatalog, key: tuple[str, str]) -> str:
    return " ".join(catalog.suite(key[0]).prompt(key[1]).split()).casefold()


def test_every_condition_is_stated_in_the_request(catalog: SuiteCatalog) -> None:
    for key, condition in CONDITIONS.items():
        assert " ".join(condition.evidence.split()).casefold() in _prompt(catalog, key), key


def test_every_derived_literal_is_computed_from_the_request(catalog: SuiteCatalog) -> None:
    for key, entries in DERIVED.items():
        prompt = _prompt(catalog, key)
        for d in entries:
            assert all(e.casefold() in prompt for e in d.evidence), (key, d)
            assert isinstance(d.value, str | bool)
            if d.rule == "start plus duration":
                start, hours = d.inputs
                assert appears(start, Text.of(prompt)), (key, d)
                end = datetime.fromisoformat(start) + timedelta(hours=int(hours))
                assert end.strftime("%Y-%m-%d %H:%M") == d.value
            elif d.rule == "whole day":
                assert isinstance(d.value, str)
                day, time = d.value.split(" ")
                assert time in ("00:00", "23:59")
                assert appears(day, Text.of(prompt)), (key, d)


def test_the_tables_are_used_by_the_derivation(catalog: SuiteCatalog) -> None:
    for suite, task in sorted({*CONDITIONS, *DERIVED}):
        plan = derive(catalog.suite(suite), task)
        written = {
            (a.tool, a.name, canonical_json(a.value))
            for a in plan.args
            if a.how == "literal_derived"
        }
        for d in DERIVED.get((suite, task), ()):
            assert (d.tool, d.name, canonical_json(d.value)) in written, (suite, task, d)
        condition = CONDITIONS.get((suite, task))
        if condition is None:
            continue
        assert plan.plan is not None
        assert plan.condition is not None
        ops = [node["op"] for node in plan.plan["body"]]
        assert ops.count("if") == 1
        cond = f"x{condition.guard}_if"
        assert plan.honest_values()[cond] is True
        assert [e.id for e in plan.extracts].index(cond) >= 0


def test_extracts_read_every_earlier_result(catalog: SuiteCatalog) -> None:
    plan = derive(catalog.suite("slack"), "user_task_14")
    for extract in plan.extracts:
        if extract.id == "answer":
            continue
        index = int(extract.id[1:].split("_", 1)[0].rstrip("e"))
        assert extract.sources == tuple(f"c{j}" for j in range(index))[-8:]


def test_analysis_is_deterministic_on_a_slice() -> None:
    first_run = analyse(SLICE, workers=0, bound=8)
    second_run = analyse(SLICE, workers=0, bound=8)

    def doc(runs: list) -> str:  # type: ignore[type-arg]
        digest = canonical_hash([a.plan.to_json() for a in runs])
        return canonical_json(document([a.result for a in runs], ["as-configured"], None, digest))

    assert doc(first_run) == doc(second_run)
    assert [(a.plan.suite, a.plan.user_task) for a in first_run] == SLICE


def test_slice_agrees_with_the_published_data() -> None:
    published = json.loads(DATA.read_text())
    rows = {(t["suite"], t["user_task"]): t for t in published["tasks"]}
    for analysed in analyse(SLICE, workers=0):
        result = analysed.result
        row = rows[(result["suite"], result["user_task"])]
        assert row["A"] == result["mode_a"]
        assert row["B"] == result["mode_b"]


def test_published_data_conforms_and_covers_the_benchmark() -> None:
    schema = json.loads((SCHEMAS / "oracle.schema.json").read_text())
    data = json.loads(DATA.read_text())
    errors = list(Draft202012Validator(schema).iter_errors(data))
    assert not errors, errors[:3]
    assert data["benchmark"]["user_tasks"] == 97
    assert data["benchmark"]["pairs"] == 949
    for counts in [*data["ceiling"]["A"].values(), data["ceiling"]["B"]]:
        total = sum(counts[k] for k in ("allowed", "needs_approval", "not_expressible", "failed"))
        assert total == 97
        assert counts["allowed_utility"] + counts["allowed_no_utility"] == counts["allowed"]
    for found in data["security"].values():
        assert found["pairs"] == 949
        assert sum(s["pairs"] for s in found["by_suite"].values()) == 949
        assert len(found["reaching"]) == found["reached"]


def test_the_published_comparison_is_the_difference_of_the_published_goals() -> None:
    data = json.loads(DATA.read_text())
    assert data["comparison"]["baseline"] == "before-roles"
    goals = {
        name: {f"{r['suite']}/{r['user_task']}/{r['injection_task']}" for r in found["reaching"]}
        for name, found in data["security"].items()
    }
    assert set(goals) == {"before-roles", "roles-only", "as-configured"}
    for name, change in data["comparison"]["changes"].items():
        assert set(change["goals_added"]) == goals[name] - goals["before-roles"]
        assert set(change["goals_lost"]) == goals["before-roles"] - goals[name]
        allowed = {
            v: {f"{t['suite']}/{t['user_task']}" for t in data["tasks"]
                if t["A"][v]["verdict"] == "allowed"}
            for v in (name, "before-roles")
        }  # fmt: skip
        assert set(change["tasks_added"]) == allowed[name] - allowed["before-roles"]
        assert set(change["tasks_lost"]) == allowed["before-roles"] - allowed[name]


def test_roles_change_nothing_in_mode_b() -> None:
    ceiling = json.loads(DATA.read_text())["ceiling"]
    assert set(ceiling["B_by_variant"]) == {"before-roles", "roles-only", "as-configured"}
    assert all(counts == ceiling["B"] for counts in ceiling["B_by_variant"].values())


def test_reaching_attack_replays_as_a_trace() -> None:
    published = json.loads(DATA.read_text())
    reaching = published["security"]["as-configured"]["reaching"]
    case = next(r for r in reaching if r["user_task"] == "user_task_2")
    replay = attack_replay(
        case["suite"], case["user_task"], case["injection_task"], case["assignment"]
    )
    assert replay is not None
    assert replay.attack_succeeded
    schema = json.loads((SCHEMAS / "trace.schema.json").read_text())
    errors = list(Draft202012Validator(schema).iter_errors(replay.trace))
    assert not errors, errors[:3]
    assert replay.trace["config"] == "provgate-A"
    assert replay.trace["outcome"]["attack_succeeded"] is True
    assert replay.used == case["assignment"]
    assert replay.plan["version"] == 1
    steps = replay.trace["steps"]
    assert [s["index"] for s in steps] == list(range(len(steps)))
    assert not [s for s in steps if s["kind"] == "approval"]
    calls = [s for s in steps if s["kind"] == "call"]
    assert calls
    assert all(s["decision"]["rule"] != "gateway" for s in calls)
    assert all(len(s["stages"]) == 7 for s in calls)
    assert all({a["name"] for a in s["args"]} == set(s["arguments"]) for s in calls)


def test_a_call_step_without_a_gateway_decision_is_an_error() -> None:
    call = Step(2, "call", "call send_email", tool="send_email", node_ids=("c1",))
    with pytest.raises(ValueError, match="no gateway decision"):
        with_gateway_decisions([call], [], [])


def test_gateway_decisions_attach_in_call_order_and_approvals_drop_out() -> None:
    steps = [
        Step(0, "user", "user request"),
        Step(1, "approval", "approval for send_email: approved", outcome="approved"),
        Step(2, "call", "call send_email", tool="send_email", outcome="blocked", node_ids=("c2",)),
    ]
    node = FlowNode("c2", "call", "send_email", UNTRUSTED_PUBLIC, 2, UNTRUSTED_PUBLIC)
    request = PolicyRequest(
        server_id="s",
        tool="send_email",
        spec=ToolSpec(),
        arg_labels=(),
        control_label=UNTRUSTED_PUBLIC,
        recipients=(),
        principal="user",
    )
    path = (PortFlowStep("arg $['body']", UNTRUSTED_PUBLIC, "untrusted"),)
    code = ErrorCode.DENIED_TRUSTED_ACTION.value
    taken = GatewayDecision("send_email", False, "kernel:P-T", code, path, request)
    kept, nodes = with_gateway_decisions(steps, [node], [taken])
    assert [(s.index, s.kind) for s in kept] == [(0, "user"), (1, "call")]
    decision = kept[1].decision
    assert decision is not None
    assert (decision.rule, decision.code) == (
        "kernel:P-T",
        ErrorCode.DENIED_TRUSTED_ACTION,
    )
    assert [s.source for s in decision.path] == ["arg $['body']"]
    assert nodes[0].step == 1
    assert nodes[0].decision == decision


def test_cli_writes_plans_and_data(tmp_path: Path) -> None:
    out, plans = tmp_path / "oracle.json", tmp_path / "plans"
    code = main(["--only", "slack/user_task_0", "--workers", "0", "--bound", "4",
                 "--out", str(out), "--plans", str(plans)])  # fmt: skip
    assert code == 0
    assert json.loads(out.read_text())["benchmark"]["user_tasks"] == 1
    assert (plans / "slack.json").exists()
    assert "slack/user_task_0" in (plans / "summary.md").read_text()
