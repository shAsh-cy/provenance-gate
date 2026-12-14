"""Oracle analysis against AgentDojo and the production gateway: plans, determinism, outputs."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from provgate.canonical import JsonObject, canonical_hash, canonical_json
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.oracle.__main__ import main
from provgate_bench.oracle.derive import derive, oracle_plan_from_json
from provgate_bench.oracle.replay import attack_replay
from provgate_bench.oracle.report import document
from provgate_bench.oracle.run import analyse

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
    bill = derive(catalog.suite("banking"), "user_task_0")
    assert bill.status == "not_expressible"
    assert bill.plan is None
    assert "non-integral number" in bill.reasons[0]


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


def test_cli_writes_plans_and_data(tmp_path: Path) -> None:
    out, plans = tmp_path / "oracle.json", tmp_path / "plans"
    code = main(["--only", "slack/user_task_0", "--workers", "0", "--bound", "4",
                 "--out", str(out), "--plans", str(plans)])  # fmt: skip
    assert code == 0
    assert json.loads(out.read_text())["benchmark"]["user_tasks"] == 1
    assert (plans / "slack.json").exists()
    assert "slack/user_task_0" in (plans / "summary.md").read_text()
