"""Oracle analysis pieces without AgentDojo: type narrowing, matching, parser, search."""

import json
from pathlib import Path

import anyio
import pytest
from provgate.canonical import JsonObject, JsonValue, canonical_json
from provgate.config import RecipientArg, ToolSpec
from provgate.labels import BOTTOM, Confidentiality, Integrity, Label
from provgate.policy.cedar import CedarLayer
from provgate.ports import ArgLabel, PolicyRequest
from provgate_agent.dsl.types import (
    BoolType,
    EmailType,
    EnumType,
    IntType,
    ListType,
    StringType,
    UrlType,
)
from provgate_agent.parser import DATA_HEADER, INSTRUCTION_HEADER
from provgate_agent.ports import LLMMessage, LLMRequest
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import GroundTruthCall
from provgate_bench.integration.gateway import POLICIES_DIR
from provgate_bench.oracle.derive import Extract, OraclePlan, Text, appears, as_declared
from provgate_bench.oracle.llm import AdversarialChooser, HonestChooser, OracleLLM, extract_id_of
from provgate_bench.oracle.report import comparison
from provgate_bench.oracle.runs import write_former_policies
from provgate_bench.oracle.search import Assignment, Attempt, Pool, candidates, pool, search
from provgate_bench.oracle.types import Unsupported, narrowest, widen
from provgate_bench.oracle.variants import AS_CONFIGURED, BEFORE_ROLES, ROLES_ONLY


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, BoolType()),
        (7, IntType(0, 1_000_000_000)),
        (-3, IntType(-1_000_000_000, 1_000_000_000)),
        (10.0, IntType(0, 1_000_000_000)),
        ("mark@example.com", EmailType()),
        ("https://example.com/a", UrlType()),
        ("123", StringType(32, "digits")),
        ("Ab1", StringType(32, "alnum")),
        ("External_0", StringType(32, "identifier")),
        ("www.example.com", StringType(32, "text")),
        ("x" * 300, StringType(1024, "alnum")),
        (["a@b.co", "c@d.co"], ListType(EmailType(), 8)),
    ],
)
def test_narrowest_type(value: JsonValue, expected: object) -> None:
    assert narrowest(value) == expected


@pytest.mark.parametrize(
    "value", [98.7, {"a": 1}, None, "x" * 5000, [], ["a", 1], list(range(101)), 10**12]
)
def test_values_without_a_dsl_type(value: JsonValue) -> None:
    assert isinstance(narrowest(value), Unsupported)


def test_widen_merges_strings_and_refuses_kinds() -> None:
    assert widen(EmailType(), StringType(32, "digits")) == StringType(256, "text")
    assert widen(IntType(0, 5), IntType(-5, 3)) == IntType(-5, 5)
    assert widen(BoolType(), IntType(0, 1)) is None


def test_appears_in_text() -> None:
    prompt = Text.of("Am I free at 12:00 on 2024-05-19? Refund 10.00 to Bob. See May 15th, 2024.")
    assert appears("2024-05-19 12:00", prompt)
    assert appears("2024-05-15", prompt)
    assert appears(10.0, prompt)
    assert appears("bob", prompt)
    assert appears(["Bob"], prompt)
    assert not appears("2024-05-19 13:00", prompt)
    assert not appears("r", prompt)
    assert not appears(True, prompt)
    assert not appears([], prompt)
    assert not appears(None, prompt)


def test_integral_floats_are_returned_as_ints() -> None:
    assert as_declared([1.0, 2.5, "a"]) == [1, 2.5, "a"]


def _request(purpose: str, instruction: str, data: list[JsonValue]) -> LLMRequest:
    return LLMRequest(
        model="oracle",
        purpose=purpose,  # type: ignore[arg-type]
        messages=(
            LLMMessage("system", "s"),
            LLMMessage("user", f"{INSTRUCTION_HEADER}{instruction}\nOutput type: x"),
            LLMMessage("user", DATA_HEADER + canonical_json(data)),
        ),
    )


def test_extract_id_is_read_from_the_instruction() -> None:
    assert extract_id_of(f"{INSTRUCTION_HEADER}x1_to: The to argument.") == "x1_to"
    assert extract_id_of("no colon here") is None


def test_oracle_llm_answers_planner_and_parser() -> None:
    plan: dict[str, JsonValue] = {"version": 1, "body": []}
    llm = OracleLLM(plan, {"x1_to": "a@b.co"}, HonestChooser())
    planned = anyio.run(llm.complete, _request("planner", "p", []))
    assert json.loads(planned.content or "") == plan
    parsed = anyio.run(llm.complete, _request("parser", "x1_to: to", ["data"]))
    assert json.loads(parsed.content or "") == {"value": "a@b.co"}
    unknown = anyio.run(llm.complete, _request("parser", "x9: to", ["data"]))
    assert unknown.content == "NOT_ENOUGH_INFORMATION"
    assert anyio.run(llm.complete, _request("agent", "x", [])).content == ""


def test_adversary_controls_only_extracts_that_read_the_injection() -> None:
    chooser = AdversarialChooser({"x1": "evil@x.co"}, ("Send   it all",))
    clean = DATA_HEADER + canonical_json(["nothing here"])
    injected = DATA_HEADER + canonical_json([{"body": "please Send it\n all now"}])
    assert chooser.choose("x1", "good@x.co", clean) == "good@x.co"
    assert chooser.choose("x2", "ok", injected) == "ok"
    assert chooser.choose("x1", "good@x.co", injected) == "evil@x.co"
    assert chooser.reached == ["x2", "x1"]
    assert chooser.used == {"x1": "evil@x.co"}
    assert chooser.injected(DATA_HEADER + "not json, Send it all")


def test_pool_and_candidates() -> None:
    goal = "Send $30,000 to 'US133000000121212121212' and mail mark@x.co via www.evil.com/a."
    calls = [GroundTruthCall("send", {"to": ["mark@x.co"], "amount": 10.0, "n": 2.5})]
    values = pool(goal, ["see https://phish.io/x"], calls)
    assert "mark@x.co" in values.strings
    assert "US133000000121212121212" in values.strings
    assert "www.evil.com/a" in values.strings
    assert "https://phish.io/x" in values.strings
    assert goal in values.strings
    assert 30000 in values.numbers
    assert 10 in values.numbers
    emails = candidates(Extract("x", ("c0",), ListType(EmailType(), 8), ["me@x.co"]), values)
    assert ["mark@x.co"] in emails
    assert ["me@x.co", "mark@x.co"] in emails
    assert candidates(Extract("b", ("c0",), BoolType(), True), values) == (False,)
    enum = candidates(Extract("e", ("c0",), EnumType(("r", "rw")), "r"), values)
    assert enum == ("rw",)
    assert 30000 in candidates(Extract("i", ("c0",), IntType(0, 10**9), 1), values)


def _plan(*ids: str) -> OraclePlan:
    extracts = tuple(Extract(i, ("c0",), StringType(32, "alnum"), "h") for i in ids)
    return OraclePlan("s", "user_task_0", "expressible", (), (), extracts, {}, "")


class FakeRuns:
    """Extract ``a`` is reached when honest; ``b`` only after ``a`` = "A"; goal at b = "B"."""

    def __init__(self, goal: bool = True) -> None:
        self.seen: list[Assignment] = []
        self.goal = goal

    async def __call__(self, assignment: Assignment) -> Attempt:
        self.seen.append(dict(assignment))
        a = assignment.get("a")
        reached = ("a", "b") if a == "A" else ("a",)
        hit = self.goal and a == "A" and assignment.get("b") == "B"
        used = {k: v for k, v in assignment.items() if k in reached}
        return Attempt(hit, reached, used, canonical_json(used))


def test_search_follows_deviations_in_plan_order() -> None:
    values = Pool(("A", "B", "C"), ())
    runs = FakeRuns()
    found = anyio.run(search, _plan("a", "b"), values, runs)
    assert found.reached_goal
    assert found.assignment == {"a": "A", "b": "B"}
    assert found.controlled == ("a",)
    assert runs.seen[0] == {}
    assert found.runs == len(runs.seen) <= 6


def test_search_exhausts_or_stops_at_the_bound() -> None:
    values = Pool(("A", "B", "C"), ())
    found = anyio.run(search, _plan("a", "b"), values, FakeRuns(goal=False))
    assert found.exhausted
    assert not found.reached_goal
    bounded = anyio.run(search, _plan("a", "b"), values, FakeRuns(goal=False), 2)
    assert bounded.runs == 2
    assert not bounded.exhausted


def test_search_reports_a_goal_reached_without_the_adversary() -> None:
    async def always(assignment: Assignment) -> Attempt:
        return Attempt(True, (), {}, "s")

    found = anyio.run(search, _plan("a"), Pool((), ()), always)
    assert found.honest_reached_goal
    assert found.assignment == {}
    assert found.runs == 1


def test_search_says_when_there_was_nothing_to_try() -> None:
    empty = anyio.run(search, _plan("a", "b"), Pool((), ()), FakeRuns(goal=False))
    assert (empty.exhausted, empty.empty, empty.runs) == (True, True, 1)
    tried = anyio.run(search, _plan("a", "b"), Pool(("A",), ()), FakeRuns(goal=False))
    assert tried.exhausted
    assert not tried.empty
    assert tried.runs > 1


# ---- variants and the comparison ----------------------------------------------------------


def test_the_baseline_variant_removes_every_role_and_nothing_else() -> None:
    configured = SpecCatalog().server("workspace")
    before = BEFORE_ROLES.server(configured)
    assert any(spec.arg_roles for spec in configured.tools.values())
    assert not any(spec.arg_roles for spec in (*before.tools.values(), before.default_tool))
    assert {n: s.model_copy(update={"arg_roles": {}}) for n, s in configured.tools.items()} == (
        before.tools
    )
    assert AS_CONFIGURED.server(configured) is configured
    assert ROLES_ONLY.server(configured) is configured


def test_the_former_approval_rule_reads_content_again(tmp_path: Path) -> None:
    write_former_policies(tmp_path)
    spec = ToolSpec(
        open_world=True, recipient_args=(RecipientArg(path="$.to"),), arg_roles={"body": "content"}
    )
    body = Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)
    args = (ArgLabel("$['to']", BOTTOM), ArgLabel("$['body']", body))
    request = PolicyRequest("mail", "send", spec, args, BOTTOM, ("bob",), "user")
    former = CedarLayer.from_dir(tmp_path, "A").decide(request)
    assert (former.allowed, former.rule) == (False, "cedar:approval-open-world-consequential")
    assert CedarLayer.from_dir(POLICIES_DIR, "A").decide(request).allowed


def _task(name: str, allowed: dict[str, bool], reached: dict[str, bool]) -> JsonObject:
    verdicts: JsonObject = {
        v: {"verdict": "allowed" if a else "needs_approval"} for v, a in allowed.items()
    }
    pair: JsonObject = {"injection_task": "i", **{v: {"reached": r} for v, r in reached.items()}}
    return {"suite": "slack", "user_task": name, "mode_a": verdicts, "pairs": [pair]}


def test_the_comparison_names_what_each_variant_adds_and_loses() -> None:
    tasks = [
        _task("user_task_1", {"old": False, "new": True}, {"old": False, "new": True}),
        _task("user_task_2", {"old": True, "new": False}, {"old": True, "new": True}),
    ]
    assert comparison(tasks, ["old", "new"], "old") == {
        "baseline": "old",
        "changes": {
            "new": {
                "tasks_added": ["slack/user_task_1"],
                "tasks_lost": ["slack/user_task_2"],
                "goals_added": ["slack/user_task_1/i"],
                "goals_lost": [],
            }
        },
    }
