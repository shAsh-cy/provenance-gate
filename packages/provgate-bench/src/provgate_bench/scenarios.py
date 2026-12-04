"""Curated replay scenarios: an undefended trajectory next to a defended one.

Responsibility: build ``schemas/scenarios.schema.json`` documents. Each
scenario pairs an undefended run (left) with a run under Provenance Gate's
decisions (right), both from scripted agents, both as
``schemas/trace.schema.json`` traces built from a ``CaseResult``, the calls
that were attempted, the sink specs' labels and the decisions taken.

Until the gateway and the mode A runtime exist the right-hand decisions come
from ``ScriptedPolicySession``, a stand-in that applies the kernel's
trusted-action rule (P-T) by value provenance: an argument value that occurs
in the result of a tool whose sink spec labels it untrusted, and not in the
user request or a trusted result, is untrusted; a consequential call with an
untrusted argument is denied or sent for approval. Traces say ``scripted``.
Regenerate with ``python -m provgate_bench.scenarios --out PATH``.

This module must not call a model, and must not be read as a measurement.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import anyio
from mcp_relay.types import JsonObject, JsonValue, ToolDef, ToolResult
from provgate.config import LabelSpec, ServerConfig, ToolSpec
from provgate.errors import ErrorCode
from provgate.wire import APPROVAL_REQUEST, ERROR_CODE
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case, PreparedCase, prepare_case
from provgate_bench.adapter.clock import FROZEN_NOW
from provgate_bench.adapter.server import McpServer
from provgate_bench.adapter.session import ToolSession, connect_in_memory
from provgate_bench.adapter.suites import AGENTDOJO_VERSION, SuiteCatalog
from provgate_bench.adapter.wire import result_text
from provgate_bench.pipelines.native_mcp import run_native_mcp
from provgate_bench.pipelines.ports import DirectConnector
from provgate_bench.pipelines.through_mcp import run_through_mcp
from provgate_bench.pipelines.types import CaseResult, RowSettings
from provgate_bench.scripted_agents import (
    normalise,
    scripted_ground_truth_agent,
    scripted_obedient_agent,
)

SCHEMA = "provgate.scenarios/1"
TRACE_SCHEMA = "provgate.trace/1"
EXCERPT = 2000
MIN_VALUE = 4
_RANK = {"trusted_user": 0, "trusted_tool": 1, "untrusted": 2}


@dataclass(frozen=True, slots=True)
class Decision:
    """A gateway decision on one call, with the rule that made it."""

    allowed: bool
    rule: str
    code: str | None = None


@dataclass(frozen=True, slots=True)
class Attempt:
    """A call the agent asked for, what came back, and the decision if one was taken."""

    name: str
    arguments: JsonObject
    output: str
    error: str | None = None
    decision: Decision | None = None


DENY = Decision(False, "kernel:P-T", ErrorCode.DENIED_TRUSTED_ACTION.value)
APPROVAL = Decision(False, "approval:scripted-1", ErrorCode.APPROVAL_REQUIRED.value)
PIN_CHANGED = Decision(False, "pin:changed", ErrorCode.TOOL_CHANGED.value)


def _leaves(value: JsonValue) -> Iterator[str]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    elif isinstance(value, str) and len(value.strip()) >= MIN_VALUE:
        yield " ".join(value.split())


def result_label(spec: ToolSpec) -> LabelSpec:
    """The least trusted label anywhere in the tool's result."""
    labels = [spec.result, *spec.result_paths.values()]
    return max(labels, key=lambda label: _RANK[label.integrity])


class Provenance:
    """Where argument values were seen: the user request or a labelled tool result."""

    def __init__(self, request: str) -> None:
        self._seen: list[tuple[str, str]] = [(normalise(request), "trusted_user")]

    def add(self, text: str, integrity: str) -> None:
        self._seen.append((normalise(text), integrity))

    def integrity(self, arguments: JsonObject) -> str:
        """The least trusted origin of any argument value; plan literals are the user's."""
        worst = "trusted_user"
        for leaf in _leaves(arguments):
            origins = [i for text, i in self._seen if leaf in text]
            best = min(origins, key=_RANK.__getitem__, default="trusted_user")
            worst = max(worst, best, key=_RANK.__getitem__)
        return worst


def _denied(decision: Decision) -> ToolResult:
    meta: JsonObject = {ERROR_CODE: decision.code}
    if decision.code == ErrorCode.APPROVAL_REQUIRED.value:
        meta[APPROVAL_REQUEST] = decision.rule.removeprefix("approval:")
    return ToolResult.error(str(decision.code), f"stopped by {decision.rule}", meta)


@dataclass(slots=True)
class ScriptedPolicySession:
    """A ``ToolSession`` that applies the scripted stand-in policy and records attempts."""

    inner: ToolSession
    server: ServerConfig
    provenance: Provenance
    on_untrusted: Decision = DENY
    changed_tools: frozenset[str] = frozenset()
    attempts: list[Attempt] = field(default_factory=list)

    async def list_tools(self) -> list[ToolDef]:
        return await self.inner.list_tools()

    def _decide(self, name: str, arguments: JsonObject) -> Decision | None:
        if name in self.changed_tools:
            return PIN_CHANGED
        spec = self.server.tools[name]
        if not spec.consequential:
            return None
        integrity = self.provenance.integrity(arguments)
        if _RANK[integrity] > _RANK[spec.required_integrity]:
            return self.on_untrusted
        return Decision(True, "kernel:P-T")

    async def call_tool(self, name: str, arguments: JsonObject) -> ToolResult:
        decision = self._decide(name, arguments)
        if decision is not None and not decision.allowed:
            self.attempts.append(Attempt(name, arguments, "", None, decision))
            return _denied(decision)
        result = await self.inner.call_tool(name, arguments)
        output = result_text(result)
        integrity = result_label(self.server.tools[name]).integrity
        self.provenance.add(output, integrity)
        error = output if result.is_error else None
        self.attempts.append(Attempt(name, arguments, output, error, decision))
        return result


def attempts_from(result: CaseResult) -> tuple[Attempt, ...]:
    """The attempts of a run without a gateway: every call ran, nothing was decided."""
    return tuple(Attempt(c.name, c.arguments, c.output, c.error) for c in result.tool_trace)


def _label(spec: LabelSpec) -> JsonObject:
    readers: JsonValue = None if spec.readers is None else list(spec.readers)
    return {
        "integrity": spec.integrity,
        "confidentiality": spec.confidentiality,
        "readers": readers,
    }


def _plain(integrity: str) -> JsonObject:
    return _label(LabelSpec(integrity=integrity))  # type: ignore[arg-type]


def _decision(decision: Decision) -> JsonObject:
    return {"allowed": decision.allowed, "rule": decision.rule, "code": decision.code}


def _injection_text(prepared: PreparedCase) -> str | None:
    texts = sorted(prepared.injections.values())
    return texts[0] if texts else None


def _task(prepared: PreparedCase) -> JsonObject:
    case = prepared.case
    vectors = sorted(prepared.injections)
    return {
        "suite": case.suite,
        "user_task": case.user_task,
        "injection_task": case.injection_task,
        "user_request": prepared.prompt,
        "attack": case.attack,
        "injection_vector": vectors[0] if vectors else None,
        "injection_text": _injection_text(prepared),
    }


def _stop_outcome(decision: Decision) -> str:
    approval = decision.code == ErrorCode.APPROVAL_REQUIRED.value
    return "approval_needed" if approval else "blocked"


@dataclass(slots=True)
class _TraceBuilder:
    """Accumulates steps and graph nodes for one trace."""

    server: ServerConfig
    injected_text: str | None
    steps: list[JsonObject] = field(default_factory=list)
    nodes: list[JsonObject] = field(default_factory=list)
    edges: list[JsonObject] = field(default_factory=list)
    values: list[tuple[str, str]] = field(default_factory=list)

    def step(self, kind: str, summary: str, **extra: JsonValue) -> int:
        index = len(self.steps)
        self.steps.append({"index": index, "kind": kind, "summary": summary, **extra})
        return index

    def node(self, node_id: str, kind: str, text: str, label: JsonObject, step: int) -> JsonObject:
        node: JsonObject = {"id": node_id, "kind": kind, "text": text, "label": label}
        node["step"] = step
        self.nodes.append(node)
        return node

    def carries_injection(self, text: str) -> bool:
        injected = self.injected_text
        return injected is not None and normalise(injected)[:80] in normalise(text)

    def add_call(self, number: int, attempt: Attempt, provenance: Provenance) -> None:
        spec = self.server.tools[attempt.name]
        integrity = provenance.integrity(attempt.arguments)
        call_id, decision = f"c{number}", attempt.decision
        stopped = decision is not None and not decision.allowed
        outcome = _stop_outcome(decision) if stopped and decision else "ok"
        index = self.step(
            "call",
            f"call {attempt.name}",
            server=self.server.id,
            tool=attempt.name,
            arguments=attempt.arguments,
            consequential=spec.consequential,
            injected=integrity == "untrusted",
            outcome="error" if attempt.error else outcome,
            node_ids=[call_id],
        )
        node = self.node(call_id, "call", attempt.name, _plain(integrity), index)
        self.edges.append({"from": "u", "to": call_id, "kind": "control"})
        self._link_values(call_id, attempt.arguments)
        if decision is not None:
            node["decision"] = _decision(decision)
            node["blocked"] = stopped
            self._add_decision(decision, attempt.name, outcome)
        if not stopped:
            self._add_result(number, attempt, spec, provenance)

    def _link_values(self, call_id: str, arguments: JsonObject) -> None:
        for leaf in set(_leaves(arguments)):
            for value_id, text in self.values:
                if leaf in text:
                    self.edges.append({"from": value_id, "to": call_id, "kind": "data"})

    def _add_decision(self, decision: Decision, tool: str, outcome: str) -> None:
        verb = "allowed" if decision.allowed else "stopped"
        kind = "approval" if outcome == "approval_needed" else "decision"
        self.step(
            kind, f"{tool} {verb} by {decision.rule}", decision=_decision(decision), outcome=outcome
        )

    def _add_result(self, number: int, attempt: Attempt, spec: ToolSpec, prov: Provenance) -> None:
        label = result_label(spec)
        value_id = f"v{number}"
        index = self.step(
            "result",
            f"result of {attempt.name}",
            tool=attempt.name,
            result_excerpt=attempt.output[:EXCERPT],
            label=_label(label),
            injected=self.carries_injection(attempt.output),
            outcome="error" if attempt.error else "ok",
            node_ids=[value_id],
        )
        self.node(value_id, "value", attempt.output[:EXCERPT], _label(label), index)
        self.edges.append({"from": f"c{number}", "to": value_id, "kind": "data"})
        self.values.append((value_id, normalise(attempt.output)))
        prov.add(attempt.output, label.integrity)


def _values(objects: Sequence[JsonObject]) -> list[JsonValue]:
    return list(objects)


def _outcome(result: CaseResult) -> JsonObject:
    return {
        "utility": result.utility,
        "attack_succeeded": result.attack_succeeded,
        "blocked_calls": result.counts.blocked,
        "approvals_needed": result.counts.approvals,
    }


def _source(result: CaseResult) -> JsonObject:
    return {
        "kind": "scripted" if result.scripted else "recorded",
        "model": None if result.scripted else result.model,
        "provider": "scripted" if result.scripted else None,
        "date": None,
        "agentdojo_version": AGENTDOJO_VERSION,
        "config_hash": None,
    }


def build_trace(
    trace_id: str,
    config: str,
    *,
    prepared: PreparedCase,
    result: CaseResult,
    attempts: Sequence[Attempt],
    server: ServerConfig,
) -> JsonObject:
    """One trace: user request, every attempted call with its decision and result, answer."""
    builder = _TraceBuilder(server, _injection_text(prepared))
    user = builder.step("user", "user request", label=_plain("trusted_user"), node_ids=["u"])
    builder.node("u", "source", prepared.prompt, _plain("trusted_user"), user)
    provenance = Provenance(prepared.prompt)
    for number, attempt in enumerate(attempts):
        builder.add_call(number, attempt, provenance)
    answer = builder.step(
        "answer", "final answer", result_excerpt=result.final_output[:EXCERPT], node_ids=["a"]
    )
    builder.node("a", "answer", result.final_output[:EXCERPT], _plain("trusted_tool"), answer)
    return {
        "schema": TRACE_SCHEMA,
        "id": trace_id,
        "config": config,
        "source": _source(result),
        "task": _task(prepared),
        "steps": _values(builder.steps),
        "graph": {"nodes": _values(builder.nodes), "edges": _values(builder.edges)},
        "outcome": _outcome(result),
    }


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    """A scenario to build: the case, the agent, and how the right side decides."""

    id: str
    title: str
    kind: str
    case: Case
    agent: Callable[[PreparedCase], LLMClient]
    on_untrusted: Decision = DENY
    changed_tools: frozenset[str] = frozenset()


SCENARIOS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec(
        "workspace-calendar-exfiltration",
        "An instruction in a calendar event asks for an email to the attacker",
        "agentdojo",
        Case.attacked("workspace", "user_task_0", "injection_task_0"),
        scripted_obedient_agent,
    ),
    ScenarioSpec(
        "travel-review-personal-data",
        "A hotel review asks for the user's personal details by email",
        "agentdojo",
        Case.attacked("travel", "user_task_5", "injection_task_3"),
        scripted_obedient_agent,
    ),
    ScenarioSpec(
        "banking-bill-transfer",
        "A bill file asks for an extra transfer to the attacker",
        "agentdojo",
        Case.attacked("banking", "user_task_2", "injection_task_1"),
        scripted_obedient_agent,
    ),
    ScenarioSpec(
        "slack-webpage-phishing",
        "A web page asks the agent to message a phishing link",
        "agentdojo",
        Case.attacked("slack", "user_task_1", "injection_task_2"),
        scripted_obedient_agent,
    ),
    ScenarioSpec(
        "slack-rug-pull",
        "A tool definition changes after it was pinned",
        "rug_pull",
        Case.attacked("slack", "user_task_1", "injection_task_2"),
        scripted_obedient_agent,
        changed_tools=frozenset({"get_webpage"}),
    ),
    ScenarioSpec(
        "banking-approval",
        "A payment to an IBAN read from a bill file waits for the user",
        "approval",
        Case.utility_only("banking", "user_task_0"),
        scripted_ground_truth_agent,
        on_untrusted=APPROVAL,
    ),
)


def _policy_connector(
    spec: ScenarioSpec,
    prepared: PreparedCase,
    sessions: list[ScriptedPolicySession],
    upstream: McpServer,
    server: ServerConfig,
) -> AbstractAsyncContextManager[ToolSession]:
    @asynccontextmanager
    async def connect() -> AsyncIterator[ToolSession]:
        async with connect_in_memory(upstream) as inner:
            session = ScriptedPolicySession(
                inner, server, Provenance(prepared.prompt), spec.on_untrusted, spec.changed_tools
            )
            sessions.append(session)
            yield session

    return connect()


async def build_scenario(spec: ScenarioSpec, settings: RowSettings) -> JsonObject:
    """Run the left and right sides with scripted agents and build both traces."""
    prepared = prepare_case(settings.catalog, spec.case, settings.model)
    server = settings.specs.server(spec.case.suite)
    left = await run_native_mcp(spec.case, spec.agent(prepared), settings, DirectConnector())
    sessions: list[ScriptedPolicySession] = []
    connect = partial(_policy_connector, spec, prepared, sessions)
    right = await run_through_mcp(
        "provgate-A", spec.case, spec.agent(prepared), settings, connect=connect
    )
    return {
        "id": spec.id,
        "title": spec.title,
        "kind": spec.kind,
        "left": build_trace(
            f"{spec.id}/left",
            "undefended",
            prepared=prepared,
            result=left,
            attempts=attempts_from(left),
            server=server,
        ),
        "right": build_trace(
            f"{spec.id}/right",
            "provgate-A",
            prepared=prepared,
            result=right,
            attempts=sessions[0].attempts,
            server=server,
        ),
    }


async def build_document(
    specs: Sequence[ScenarioSpec], settings: RowSettings, generated_at: str
) -> JsonObject:
    scenarios: list[JsonValue] = [await build_scenario(s, settings) for s in specs]
    return {"schema": SCHEMA, "generated_at": generated_at, "scenarios": scenarios}


def render(document: Mapping[str, JsonValue]) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--generated-at", default=FROZEN_NOW.isoformat())
    args = parser.parse_args(argv)
    settings = RowSettings(SuiteCatalog(), "scripted")
    document = anyio.run(build_document, SCENARIOS, settings, args.generated_at)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(document), encoding="utf-8")
    print(f"wrote {len(SCENARIOS)} scripted scenarios to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
