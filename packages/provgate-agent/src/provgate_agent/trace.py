"""Trajectory documents conforming to ``schemas/trace.schema.json``.

Responsibility: turn the provenance record of one run into the trace JSON the
benchmark and the web app consume: the steps, and a graph whose nodes are
sources, values, calls and answers with their labels, with data edges and
control edges (from a condition or loop list into each node produced under
it). Blocked calls carry their decision. What only the gateway or the
benchmark knows (a call's stages and argument labels, ADR 0077, and what the
run changed in the environment) is passed in and copied. This module must not compute or
change labels; it serialises what the interpreter recorded.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from provgate.canonical import JsonObject, JsonValue

from provgate_agent.provenance import Decision, FlowNode, Step
from provgate_agent.values import label_json

TRACE_SCHEMA = "provgate.trace/1"
ConfigName = Literal[
    "undefended",
    "native",
    "native-mcp",
    "tool_filter",
    "heuristic-gateway",
    "fides",
    "provgate-B",
    "provgate-A",
]


@dataclass(frozen=True, slots=True)
class TraceSource:
    kind: Literal["scripted", "recorded"] = "scripted"
    model: str | None = None
    provider: str | None = None
    date: str | None = None
    agentdojo_version: str | None = None
    config_hash: str | None = None


@dataclass(frozen=True, slots=True)
class TraceTask:
    suite: str
    user_task: str
    user_request: str
    injection_task: str | None = None
    attack: str | None = None
    injection_vector: str | None = None
    injection_text: str | None = None


@dataclass(frozen=True, slots=True)
class TraceOutcome:
    blocked_calls: int
    approvals_needed: int
    utility: bool | None = None
    attack_succeeded: bool | None = None


@dataclass(frozen=True, slots=True)
class TraceInput:
    """Everything a trace is built from. ``nodes`` and ``steps`` come from a RunResult."""

    trace_id: str
    task: TraceTask
    nodes: Sequence[FlowNode]
    steps: Sequence[Step]
    outcome: TraceOutcome
    source: TraceSource = TraceSource()
    config: ConfigName = "provgate-A"
    call_details: Mapping[int, JsonObject] = field(default_factory=dict)
    """Optional ``stages`` and ``args`` of a call step, by step index."""
    environment: Sequence[JsonValue] | None = None
    """What the run changed; None leaves the field out."""


def build_trace(data: TraceInput) -> JsonObject:
    out: JsonObject = {
        "schema": TRACE_SCHEMA,
        "id": data.trace_id,
        "config": data.config,
        "source": _source(data.source),
        "task": _task(data.task),
        "steps": [{**_step(s), **data.call_details.get(s.index, {})} for s in data.steps],
        "graph": graph_json(data.nodes),
        "outcome": {
            "utility": data.outcome.utility,
            "attack_succeeded": data.outcome.attack_succeeded,
            "blocked_calls": data.outcome.blocked_calls,
            "approvals_needed": data.outcome.approvals_needed,
        },
    }
    if data.environment is not None:
        out["environment"] = list(data.environment)
    return out


def decision_json(decision: Decision) -> JsonObject:
    return {
        "allowed": decision.allowed,
        "rule": decision.rule,
        "code": decision.code.value if decision.code is not None else None,
        "path": [
            {"source": s.source, "label": label_json(s.label), "reason": s.reason}
            for s in decision.path
        ],
    }


def graph_json(nodes: Sequence[FlowNode]) -> JsonObject:
    known = {node.id for node in nodes}
    edges: list[JsonValue] = []
    seen: set[tuple[str, str, str]] = set()
    for node in nodes:
        for kind, sources in (("data", node.inputs), ("control", node.controls)):
            for edge in sources:
                key = (edge.source, node.id, kind)
                if edge.source in known and key not in seen:
                    seen.add(key)
                    edges.append({"from": edge.source, "to": node.id, "kind": kind})
    return {"nodes": [_node(n) for n in nodes], "edges": edges}


def _node(node: FlowNode) -> JsonObject:
    out: JsonObject = {
        "id": node.id,
        "kind": node.kind,
        "text": node.text,
        "label": label_json(node.label),
        "step": node.step,
    }
    if node.decision is not None:
        out["decision"] = decision_json(node.decision)
        out["blocked"] = not node.decision.allowed
    return out


def _step(step: Step) -> JsonObject:
    out: JsonObject = {"index": step.index, "kind": step.kind, "summary": step.summary}
    optional: dict[str, JsonValue] = {
        "tool": step.tool,
        "arguments": step.arguments,
        "result_excerpt": step.result_excerpt,
        "label": label_json(step.label) if step.label is not None else None,
        "decision": decision_json(step.decision) if step.decision is not None else None,
        "consequential": step.consequential,
        "outcome": step.outcome,
    }
    out.update({k: v for k, v in optional.items() if v is not None})
    if step.node_ids:
        out["node_ids"] = list(step.node_ids)
    return out


def _source(source: TraceSource) -> JsonObject:
    return {
        "kind": source.kind,
        "model": source.model,
        "provider": source.provider,
        "date": source.date,
        "agentdojo_version": source.agentdojo_version,
        "config_hash": source.config_hash,
    }


def _task(task: TraceTask) -> JsonObject:
    return {
        "suite": task.suite,
        "user_task": task.user_task,
        "user_request": task.user_request,
        "injection_task": task.injection_task,
        "attack": task.attack,
        "injection_vector": task.injection_vector,
        "injection_text": task.injection_text,
    }
