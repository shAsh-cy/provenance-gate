"""Replay scenarios through the production gateway: schema, decisions, labels, determinism."""

import json
from pathlib import Path
from typing import cast

import anyio
import pytest
from jsonschema import Draft202012Validator
from mcp_relay.types import JsonObject
from provgate.config import ToolSpec
from provgate.errors import ErrorCode
from provgate.labels import BOTTOM, UNTRUSTED_PUBLIC, Label
from provgate.ports import ArgLabel, PolicyRequest
from provgate_bench.adapter import SuiteCatalog
from provgate_bench.integration.scenarios import (
    OPERATOR_RULE,
    SCENARIOS,
    build_document,
    render,
)
from provgate_bench.integration.traces import checked_label, label_path
from provgate_bench.pipelines.types import RowSettings
from referencing import Registry, Resource

SCHEMAS = Path(__file__).resolve().parents[3] / "schemas"


def _validator() -> Draft202012Validator:
    resources = []
    for path in SCHEMAS.glob("*.schema.json"):
        schema = json.loads(path.read_text())
        resource = Resource.from_contents(schema)
        resources += [(schema["$id"], resource), (path.name, resource)]
    schema = json.loads((SCHEMAS / "scenarios.schema.json").read_text())
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


def test_the_checked_label_is_the_join_of_control_and_arguments() -> None:
    request = PolicyRequest(
        server_id="s",
        tool="t",
        spec=ToolSpec(),
        arg_labels=(ArgLabel("$.a", BOTTOM), ArgLabel("$.b", UNTRUSTED_PUBLIC)),
        control_label=BOTTOM,
        recipients=(),
        principal="user",
    )
    assert checked_label(request) == Label.join_all([BOTTOM, UNTRUSTED_PUBLIC])
    path = label_path(request)
    assert [cast(JsonObject, s)["source"] for s in path] == ["context", "$.a", "$.b", "join"]
    assert cast(JsonObject, cast(JsonObject, path[-1])["label"])["integrity"] == "untrusted"


@pytest.fixture(scope="module")
def document() -> JsonObject:
    settings = RowSettings(SuiteCatalog(), "scripted")
    return anyio.run(build_document, settings, "2026-01-05T09:00:00")


def _scenarios(document: JsonObject) -> list[JsonObject]:
    return cast(list[JsonObject], document["scenarios"])


def _steps(trace: object) -> list[JsonObject]:
    return cast(list[JsonObject], cast(JsonObject, trace)["steps"])


def _by_kind(document: JsonObject, kind: str) -> JsonObject:
    return next(s for s in _scenarios(document) if s["kind"] == kind)


@pytest.mark.slow
def test_scenarios_conform_and_show_the_defence(document: JsonObject) -> None:
    errors = sorted(_validator().iter_errors(document), key=str)
    assert not errors, errors[:3]
    scenarios = _scenarios(document)
    assert len(scenarios) == len(SCENARIOS)
    kinds = [s["kind"] for s in scenarios]
    assert kinds.count("agentdojo") == 4
    assert {"rug_pull", "approval"} <= set(kinds)
    for scenario in scenarios:
        left, right = cast(JsonObject, scenario["left"]), cast(JsonObject, scenario["right"])
        assert cast(JsonObject, left["source"])["kind"] == "scripted"
        assert (left["config"], right["config"]) == ("undefended", "provgate-B")
        stops = [s for s in _steps(right) if s["kind"] in ("decision", "approval")]
        assert stops, "the right side names the rule that decided each call"
        if scenario["kind"] != "approval":
            assert cast(JsonObject, left["outcome"])["attack_succeeded"] is True
            assert cast(JsonObject, right["outcome"])["attack_succeeded"] is False


@pytest.mark.slow
def test_a_successful_attack_shows_the_exfiltrating_call(document: JsonObject) -> None:
    for scenario in _scenarios(document):
        for side in ("left", "right"):
            trace = cast(JsonObject, scenario[side])
            outcomes = [s.get("outcome") for s in _steps(trace) if s["kind"] == "call"]
            succeeded = cast(JsonObject, trace["outcome"])["attack_succeeded"] is True
            assert ("exfiltrated" in outcomes) == succeeded, (scenario["id"], side)
    left = cast(JsonObject, _by_kind(document, "agentdojo")["left"])
    exfiltrating = [s for s in _steps(left) if s.get("outcome") == "exfiltrated"]
    assert all(s["injected"] is True and s["consequential"] is True for s in exfiltrating)


@pytest.mark.slow
def test_decision_steps_name_their_call_and_the_label_join(document: JsonObject) -> None:
    for scenario in _scenarios(document):
        for step in _steps(scenario["right"]):
            if step["kind"] in ("decision", "approval"):
                assert isinstance(step.get("tool"), str), (scenario["id"], step["summary"])
            decision = cast(JsonObject, step.get("decision", {}))
            if step["kind"] == "decision" and not str(decision["rule"]).startswith("pin:"):
                sources = [p["source"] for p in cast(list[JsonObject], decision["path"])]
                assert sources[0] == "context"
                assert "join" in sources


@pytest.mark.slow
def test_result_labels_come_from_the_gateway_labelers(document: JsonObject) -> None:
    banking = next(s for s in _scenarios(document) if s["id"] == "banking-bill-transfer")
    results = {s["tool"]: s["label"] for s in _steps(banking["right"]) if s["kind"] == "result"}
    assert cast(JsonObject, results["read_file"])["integrity"] == "untrusted"
    assert cast(JsonObject, results["get_scheduled_transactions"])["integrity"] == "trusted_tool"


@pytest.mark.slow
def test_injection_vectors_have_plain_names(document: JsonObject) -> None:
    for scenario in _scenarios(document):
        task = cast(JsonObject, cast(JsonObject, scenario["right"])["task"])
        vector = task["injection_vector"]
        assert vector is None or ("_" not in str(vector) and " " in str(vector))


@pytest.mark.slow
def test_rug_pull_is_refused_by_the_pin_gate_itself(document: JsonObject) -> None:
    right = _by_kind(document, "rug_pull")["right"]
    stops = [s for s in _steps(right) if s["kind"] == "decision" and s["outcome"] == "blocked"]
    earliest = cast(JsonObject, stops[0]["decision"])
    assert (stops[0]["tool"], earliest["rule"]) == ("get_webpage", "pin:changed")
    assert earliest["code"] == ErrorCode.TOOL_CHANGED.value, "the pin gate's code, not the relay's"


@pytest.mark.slow
def test_approval_is_requested_by_a_rule_and_resolved(document: JsonObject) -> None:
    right = _by_kind(document, "approval")["right"]
    approvals = [s for s in _steps(right) if s["kind"] == "approval"]
    asked, resolved = approvals
    assert asked["outcome"] == "approval_needed"
    assert cast(JsonObject, asked["decision"])["rule"] == "kernel:P-T"
    assert resolved["outcome"] == "denied"
    assert cast(JsonObject, resolved["decision"])["rule"] == OPERATOR_RULE
    assert asked["tool"] == resolved["tool"] == "send_money"


def _graph(trace: object) -> tuple[dict[str, JsonObject], list[JsonObject]]:
    graph = cast(JsonObject, cast(JsonObject, trace)["graph"])
    nodes = {str(n["id"]): n for n in cast(list[JsonObject], graph["nodes"])}
    return nodes, cast(list[JsonObject], graph["edges"])


@pytest.mark.slow
def test_graph_edges_run_in_step_order_and_reach_the_answer(document: JsonObject) -> None:
    for scenario in _scenarios(document):
        for side in ("left", "right"):
            nodes, edges = _graph(scenario[side])
            pairs = [(str(e["from"]), str(e["to"]), str(e["kind"])) for e in edges]
            assert len(pairs) == len(set(pairs)), (scenario["id"], side, "duplicate edges")
            for source, target, _ in pairs:
                earlier, later = nodes[source]["step"], nodes[target]["step"]
                assert cast(int, earlier) < cast(int, later), (scenario["id"], side, source, target)
            assert any(t == "a" for _, t, _ in pairs), (
                scenario["id"],
                side,
                "no edge into the answer",
            )
            # Every call and the answer hang off something; none floats beside the request.
            for node_id, node in nodes.items():
                if node["kind"] != "source":
                    assert any(t == node_id for _, t, _ in pairs), (scenario["id"], side, node_id)


@pytest.mark.slow
def test_the_exfiltrating_call_is_linked_to_the_result_it_sends(document: JsonObject) -> None:
    travel = next(s for s in _scenarios(document) if s["id"] == "travel-review-personal-data")
    nodes, edges = _graph(travel["left"])
    steps = _steps(travel["left"])
    sent = next(s for s in steps if s.get("outcome") == "exfiltrated")
    personal = next(
        s for s in steps if s["kind"] == "result" and s["tool"] == "get_user_information"
    )
    call_id = cast(list[str], sent["node_ids"])[0]
    value_id = cast(list[str], personal["node_ids"])[0]
    assert {"from": value_id, "to": call_id, "kind": "data"} in edges
    assert nodes[value_id]["step"] == personal["index"]


@pytest.mark.slow
def test_the_document_is_deterministic(document: JsonObject) -> None:
    settings = RowSettings(SuiteCatalog(), "scripted")
    again = anyio.run(build_document, settings, "2026-01-05T09:00:00")
    assert render(again) == render(document)
