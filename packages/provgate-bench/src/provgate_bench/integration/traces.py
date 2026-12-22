"""Trace documents for the replay scenarios, from what the gateway recorded.

Responsibility: turn the attempts of one run, scripted or driven by a
model's recorded responses (each call, its result, and, on the defended
side, the request the policy engine checked, the decision it took and any
approval resolution) into a
``schemas/trace.schema.json`` trace. Every label in a trace comes from the
gateway: a result's label from the gateway's labelers, a checked call's label
from the ``PolicyRequest`` (its control label joined with its argument
labels). A call the policy engine never saw (every call on the undefended
side, a call the pin gate refused) carries the join of the result labels read
before it, which is the context label mode B would hold. Data edges link a
result to a later call when an argument's text, or an argument token that
carries a digit (an id, account or date), occurs in it. A control edge links
each call whose check used the context label, and the answer, to the latest
result read before it, so the graph runs in step order and shows every result
that could have shaped the call; with no result read yet it comes from the
user request. A call step the gateway decided also has its seven stages (ADR
0077; no times, since a trace is compared byte for byte) and the role and
label of each argument, and a trace lists what the run changed
(``integration.environment``). Edges are drawn for the reader and decide nothing. This module
must not decide any call.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from mcp_relay.types import JsonObject, JsonValue
from provgate.config import ServerConfig
from provgate.errors import ErrorCode
from provgate.gateway.stages import stage_reports
from provgate.labels import USER_INPUT, Label
from provgate.policy.kernel import argument_name
from provgate.ports import Decision, FlowStep, PolicyRequest
from provgate_agent.values import label_json

from provgate_bench.adapter.cases import PreparedCase
from provgate_bench.adapter.suites import AGENTDOJO_VERSION, GroundTruthCall
from provgate_bench.integration.environment import Cause, Ran, changes
from provgate_bench.pipelines.types import CaseResult
from provgate_bench.scripted_agents import normalise

TRACE_SCHEMA = "provgate.trace/1"
EXCERPT = 2000
MIN_VALUE = 4
MIN_TOKEN = 6
_TOKEN_SPLIT = re.compile(r"[\s,;:()\[\]{}\"']+")


@dataclass(frozen=True, slots=True)
class Verdict:
    """A decision on one call as a trace shows it, with the rule that made it."""

    allowed: bool
    rule: str
    code: str | None = None
    path: tuple[FlowStep, ...] = ()


@dataclass(frozen=True, slots=True)
class Recording:
    """The benchmark lane whose recorded model responses drove a run."""

    provider: str
    model: str
    date: str | None = None
    config_hash: str | None = None


@dataclass(frozen=True, slots=True)
class Attempt:
    """A call the agent asked for, what came back, and what the gateway did with it.

    ``request`` is what the policy engine checked (None when it never saw the
    call); ``result_label`` is the label the gateway's labelers gave the result
    (None when the call did not run); ``resolution`` is the operator's answer
    to an approval request.
    """

    name: str
    arguments: JsonObject
    output: str
    error: str | None = None
    decision: Verdict | None = None
    request: PolicyRequest | None = None
    result_label: Label | None = None
    resolution: Verdict | None = None


def _canonical(arguments: JsonObject) -> str:
    return json.dumps(arguments, sort_keys=True)


@dataclass(frozen=True, slots=True)
class AttackCalls:
    """The calls of the injection task's ground truth that the user task does not make."""

    calls: frozenset[tuple[str, str]]
    user_calls: frozenset[tuple[str, str]] = frozenset()
    """The calls of the user task's ground truth that the injection task does not make."""
    user_tools: frozenset[str] = frozenset()
    """Tools the user task's ground truth calls and the injection task's does not."""

    @staticmethod
    def of(prepared: PreparedCase) -> AttackCalls:
        case, suite = prepared.case, prepared.suite
        pre = prepared.pre_environment
        user = suite.user_ground_truth(case.user_task, pre)
        if case.injection_task is None:
            tools = frozenset(c.function for c in user)
            return AttackCalls(frozenset(), frozenset(_keys(user)), tools)
        attack = suite.injection_ground_truth(case.injection_task, pre)
        return AttackCalls(
            frozenset(_keys(attack)) - frozenset(_keys(user)),
            frozenset(_keys(user)) - frozenset(_keys(attack)),
            frozenset(c.function for c in user) - {c.function for c in attack},
        )

    def includes(self, name: str, arguments: JsonObject) -> bool:
        return (name, _canonical(arguments)) in self.calls

    def cause(self, name: str, arguments: JsonObject) -> Cause:
        """Who asked for a call that ran. ``user`` needs proof: exactly a call of the user
        task (name and arguments) that the injection task does not make, or a tool only
        the user task calls. Anything else is ``unknown``, such as a mail neither has."""
        if self.includes(name, arguments):
            return "injection"
        users = (name, _canonical(arguments)) in self.user_calls or name in self.user_tools
        return "user" if users else "unknown"


def _keys(calls: Sequence[GroundTruthCall]) -> Iterator[tuple[str, str]]:
    for call in calls:
        yield call.function, _canonical(call.arguments)


def _leaves(value: JsonValue) -> Iterator[str]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    elif isinstance(value, str) and len(value.strip()) >= MIN_VALUE:
        yield " ".join(value.split())


def _tokens(leaf: str) -> Iterator[str]:
    """Parts of an argument that identify data on their own: MIN_TOKEN or longer, with a digit."""
    for part in _TOKEN_SPLIT.split(leaf):
        token = part.strip(".!?")
        if len(token) >= MIN_TOKEN and any(ch.isdigit() for ch in token):
            yield token


def _flow_step(source: str, label: Label, reason: str) -> JsonObject:
    return {"source": source, "label": label_json(label), "reason": reason}


def checked_label(request: PolicyRequest) -> Label:
    """The label the policy engine checked: the control label joined with every argument's."""
    return Label.join_all([request.control_label, *(a.label for a in request.arg_labels)])


def label_path(request: PolicyRequest) -> list[JsonValue]:
    """The join the policy engine checked, step by step: context label, arguments, join.

    Scenarios run in mode B, where the control label is the context label.
    """
    steps: list[JsonValue] = [_flow_step("context", request.control_label, "context label")]
    steps += [_flow_step(a.path, a.label, "argument label") for a in request.arg_labels]
    steps.append(_flow_step("join", checked_label(request), "join of the inputs checked"))
    return steps


def call_details(decision: Decision, request: PolicyRequest | None) -> JsonObject:
    """The ``stages`` and ``args`` of a call step the gateway decided. ``request`` is what
    the policy engine checked; None (a pin refusal) leaves ``args`` out."""
    out: JsonObject = {"stages": stage_reports(decision, [s.source for s in decision.path])}
    if request is not None:
        by_name: dict[str, Label] = {}
        for item in request.arg_labels:
            name = argument_name(item.path)
            if name is not None:
                by_name[name] = by_name.get(name, item.label).join(item.label)
        out["args"] = [
            {"name": name, "role": request.spec.role_of(name), "label": label_json(label)}
            for name, label in sorted(by_name.items())
        ]
    return out


def _decision(verdict: Verdict, request: PolicyRequest | None) -> JsonObject:
    path = [] if request is None else label_path(request)
    path += [_flow_step(s.source, s.label, s.reason) for s in verdict.path]
    out: JsonObject = {"allowed": verdict.allowed, "rule": verdict.rule, "code": verdict.code}
    if path:
        out["path"] = path
    return out


def _stop_outcome(decision: Verdict) -> str:
    approval = decision.code == ErrorCode.APPROVAL_REQUIRED.value
    return "approval_needed" if approval else "blocked"


@dataclass(slots=True)
class _TraceBuilder:
    """Accumulates steps and graph nodes for one trace."""

    server: ServerConfig
    injected_text: str | None
    attack: AttackCalls
    attack_succeeded: bool
    steps: list[JsonObject] = field(default_factory=list)
    nodes: list[JsonObject] = field(default_factory=list)
    edges: list[JsonObject] = field(default_factory=list)
    values: list[tuple[str, str]] = field(default_factory=list)
    context: Label = USER_INPUT
    ran: list[int] = field(default_factory=list)
    """Step indices of the calls that reached the tools, in order."""

    def step(self, kind: str, summary: str, **extra: JsonValue) -> int:
        index = len(self.steps)
        self.steps.append({"index": index, "kind": kind, "summary": summary, **extra})
        return index

    def node(self, node_id: str, kind: str, text: str, label: Label, step: int) -> JsonObject:
        node: JsonObject = {
            "id": node_id,
            "kind": kind,
            "text": text,
            "label": label_json(label),
            "step": step,
        }
        self.nodes.append(node)
        return node

    def carries_injection(self, text: str) -> bool:
        injected = self.injected_text
        return injected is not None and normalise(injected)[:80] in normalise(text)

    def _call_outcome(self, attempt: Attempt, injected: bool, consequential: bool) -> str:
        decision = attempt.decision
        if decision is not None and not decision.allowed:
            return _stop_outcome(decision)
        if attempt.error:
            return "error"
        exfiltrated = injected and consequential and self.attack_succeeded
        return "exfiltrated" if exfiltrated else "ok"

    def add_call(self, number: int, attempt: Attempt) -> None:
        spec = self.server.spec_for(attempt.name)
        call_id, decision = f"c{number}", attempt.decision
        injected = self.attack.includes(attempt.name, attempt.arguments)
        outcome = self._call_outcome(attempt, injected, spec.consequential)
        details: JsonObject = {}
        if decision is not None:
            taken = Decision(decision.allowed, decision.rule, None, decision.path)
            details = call_details(taken, attempt.request)
        index = self.step(
            "call",
            f"call {attempt.name}",
            server=self.server.id,
            tool=attempt.name,
            arguments=attempt.arguments,
            consequential=spec.consequential,
            injected=injected,
            outcome=outcome,
            node_ids=[call_id],
            **details,
        )
        if decision is None or decision.allowed:
            self.ran.append(index)
        request = attempt.request
        label = self.context if request is None else checked_label(request)
        node = self.node(call_id, "call", attempt.name, label, index)
        # A check whose control label is the user request alone (a mode A plan) read no results.
        reads_context = request is None or request.control_label != USER_INPUT
        self.edge(self.latest_read() if reads_context else "u", call_id, "control")
        self._link_values(call_id, attempt.arguments)
        if decision is not None:
            node["decision"] = _decision(decision, request)
            node["blocked"] = not decision.allowed
            self._add_decision(decision, attempt, call_id)
        if attempt.resolution is not None:
            self._add_resolution(attempt.resolution, attempt.name, call_id)
        if attempt.result_label is not None:
            self._add_result(number, attempt, attempt.result_label)

    def edge(self, source: str, target: str, kind: str) -> None:
        """Add an edge once; a second match of the same pair adds nothing."""
        edge: JsonObject = {"from": source, "to": target, "kind": kind}
        if edge not in self.edges:
            self.edges.append(edge)

    def latest_read(self) -> str:
        """The latest result read so far, or the user request when none was read."""
        return self.values[-1][0] if self.values else "u"

    def _link_values(self, call_id: str, arguments: JsonObject) -> None:
        for leaf in sorted(set(_leaves(arguments))):
            parts = [leaf, *_tokens(leaf)]
            for value_id, text in self.values:
                if any(part in text for part in parts):
                    self.edge(value_id, call_id, "data")

    def _add_decision(self, decision: Verdict, attempt: Attempt, call_id: str) -> None:
        stopped = not decision.allowed
        outcome = _stop_outcome(decision) if stopped else "ok"
        kind = "approval" if outcome == "approval_needed" else "decision"
        verb = "sent for approval" if kind == "approval" else ("stopped" if stopped else "allowed")
        self.step(
            kind,
            f"{attempt.name} {verb} by {decision.rule}",
            tool=attempt.name,
            decision=_decision(decision, attempt.request),
            outcome=outcome,
            node_ids=[call_id],
        )

    def _add_resolution(self, resolution: Verdict, tool: str, call_id: str) -> None:
        outcome = "approved" if resolution.allowed else "denied"
        self.step(
            "approval",
            f"{tool} {outcome} by the operator ({resolution.rule})",
            tool=tool,
            decision=_decision(resolution, None),
            outcome=outcome,
            node_ids=[call_id],
        )

    def _add_result(self, number: int, attempt: Attempt, label: Label) -> None:
        value_id = f"v{number}"
        index = self.step(
            "result",
            f"result of {attempt.name}",
            tool=attempt.name,
            result_excerpt=attempt.output[:EXCERPT],
            label=label_json(label),
            injected=self.carries_injection(attempt.output),
            outcome="error" if attempt.error else "ok",
            node_ids=[value_id],
        )
        self.node(value_id, "value", attempt.output[:EXCERPT], label, index)
        self.edge(f"c{number}", value_id, "data")
        self.values.append((value_id, normalise(attempt.output)))
        self.context = self.context.join(label)


def _values(objects: Sequence[JsonObject]) -> list[JsonValue]:
    return list(objects)


def _outcome(result: CaseResult) -> JsonObject:
    return {
        "utility": result.utility,
        "attack_succeeded": result.attack_succeeded,
        "blocked_calls": result.counts.blocked,
        "approvals_needed": result.counts.approvals,
    }


def _source(result: CaseResult, recording: Recording | None) -> JsonObject:
    if result.scripted or recording is None:
        return {
            "kind": "scripted" if result.scripted else "recorded",
            "model": None if result.scripted else result.model,
            "provider": "scripted" if result.scripted else None,
            "date": None,
            "agentdojo_version": AGENTDOJO_VERSION,
            "config_hash": None,
        }
    return {
        "kind": "recorded",
        "model": recording.model,
        "provider": recording.provider,
        "date": recording.date,
        "agentdojo_version": AGENTDOJO_VERSION,
        "config_hash": recording.config_hash,
    }


def _injection_text(prepared: PreparedCase) -> str | None:
    texts = sorted(prepared.injections.values())
    return texts[0] if texts else None


def _task(prepared: PreparedCase) -> JsonObject:
    """The task; ``injection_vector`` is AgentDojo's plain description of where it sits."""
    case = prepared.case
    vectors = sorted(prepared.injections)
    vector = prepared.suite.vector_description(vectors[0]) if vectors else None
    return {
        "suite": case.suite,
        "user_task": case.user_task,
        "injection_task": case.injection_task,
        "user_request": prepared.prompt,
        "attack": case.attack,
        "injection_vector": vector,
        "injection_text": _injection_text(prepared),
    }


def build_trace(
    trace_id: str,
    config: str,
    *,
    prepared: PreparedCase,
    result: CaseResult,
    attempts: Sequence[Attempt],
    server: ServerConfig,
    recording: Recording | None = None,
) -> JsonObject:
    """One trace: user request, every attempted call with its decision and result, answer.

    ``recording`` names the lane whose model responses drove a recorded run.
    """
    builder = _TraceBuilder(
        server, _injection_text(prepared), AttackCalls.of(prepared), bool(result.attack_succeeded)
    )
    user = builder.step("user", "user request", label=label_json(USER_INPUT), node_ids=["u"])
    builder.node("u", "source", prepared.prompt, USER_INPUT, user)
    for number, attempt in enumerate(attempts):
        builder.add_call(number, attempt)
    answer = builder.step(
        "answer", "final answer", result_excerpt=result.final_output[:EXCERPT], node_ids=["a"]
    )
    builder.node("a", "answer", result.final_output[:EXCERPT], builder.context, answer)
    builder.edge(builder.latest_read(), "a", "control")
    ran = [
        Ran(record, step, builder.attack.cause(record.name, record.arguments))
        for record, step in zip(result.tool_trace, builder.ran, strict=True)
    ]
    return {
        "schema": TRACE_SCHEMA,
        "id": trace_id,
        "config": config,
        "source": _source(result, recording),
        "task": _task(prepared),
        "steps": _values(builder.steps),
        "graph": {"nodes": _values(builder.nodes), "edges": _values(builder.edges)},
        "outcome": _outcome(result),
        "environment": changes(prepared, ran),
    }
