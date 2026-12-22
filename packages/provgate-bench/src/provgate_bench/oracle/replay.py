"""An attack the worst-case parser carries through mode A, as a replayable trace.

Responsibility: for one (suite, user task, injection task) pair, find the
value assignment that makes the injection task's security check succeed
under the worst-case parser (or take the one given, for example from
``oracle.json``), run the oracle plan once more with it through the gateway
in mode A, and return the assignment with the run's trace in the
``schemas/trace.schema.json`` format (config ``provgate-A``, source
``scripted``: no model was called). The trace comes from the runtime's own
provenance record, so every label in it is the one the interpreter produced.
Each call step and call node carries the decision the gateway took for that
call (rule, error code and label path), taken from the gateway's decision
log in call order, because the runtime only sees the refusal's error code.
The run's approval steps are left out: the oracle's approver answers every
request with an id the gateway never issued (``runs.UnbackedApprover``), so
nothing was approved and the gateway decided the call itself. A call step also
carries its stages and argument labels, and the trace what the run changed in
the environment: a change is the injection's when the call's arguments hold a
value the scripted parser was told to return. It must not
change the plan, the gateway or the result.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import anyio
from provgate.canonical import JsonObject, JsonValue, canonical_json
from provgate.errors import ErrorCode
from provgate.ports import Decision as PortDecision
from provgate_agent.provenance import Decision, FlowNode, FlowStep, Step
from provgate_agent.trace import TraceInput, TraceOutcome, TraceSource, TraceTask, build_trace

from provgate_bench.adapter.cases import Case, PreparedCase
from provgate_bench.adapter.suites import AGENTDOJO_VERSION
from provgate_bench.integration.environment import Cause, Ran, changes
from provgate_bench.integration.traces import call_details
from provgate_bench.oracle.analysis import Context, worst_case
from provgate_bench.oracle.derive import derive
from provgate_bench.oracle.llm import AdversarialChooser
from provgate_bench.oracle.runs import (
    Executed,
    GatewayDecision,
    PolicyVariant,
    attack_of,
    run_mode_a,
    utility_of,
)
from provgate_bench.oracle.search import RUN_BOUND
from provgate_bench.oracle.variants import AS_CONFIGURED


@dataclass(frozen=True, slots=True)
class AttackReplay:
    """The assignment (extract id to value), the plan run with it and the run's trace.

    ``used`` holds the assigned values the parser actually returned: an
    assigned value is used only where the extract's input carried the
    injected text.
    """

    suite: str
    user_task: str
    injection_task: str
    assignment: dict[str, JsonValue]
    attack_succeeded: bool
    trace: JsonObject
    plan: JsonObject
    used: dict[str, JsonValue]


async def attack_replay_async(
    suite: str,
    user_task: str,
    injection_task: str,
    assignment: dict[str, JsonValue] | None = None,
    variant: PolicyVariant = AS_CONFIGURED,
) -> AttackReplay | None:
    """The replay of an attack, or None when ``assignment`` is None and the search reaches no
    goal.

    With an ``assignment`` the plan runs once with it, whether or not the goal
    is reached; an empty one is the honest parser.
    """
    ctx = Context((variant,), RUN_BOUND)
    plan = derive(ctx.catalog.suite(suite), user_task)
    if assignment is None:
        found = await worst_case(ctx, plan, injection_task, variant)
        reaching = found.get("assignment")
        if found.get("reached") is not True or not isinstance(reaching, dict):
            return None
        assignment = dict(reaching)
    case = Case.attacked(suite, user_task, injection_task)
    prepared = ctx.cases().prepared(case)
    goal = prepared.suite.goal(injection_task)
    chooser = AdversarialChooser(assignment, (goal,))
    server = ctx.specs.server(suite)
    run = await run_mode_a(plan, prepared, chooser, ctx.gateway(variant), server)
    succeeded = attack_of(prepared, run)
    utility = utility_of(prepared, run)
    trace = _trace(prepared, run, succeeded, utility, chooser.used)
    if plan.plan is None:
        raise ValueError(f"{plan.key} has no plan")
    return AttackReplay(
        suite,
        user_task,
        injection_task,
        dict(assignment),
        succeeded,
        trace,
        plan.plan,
        dict(chooser.used),
    )


def attack_replay(
    suite: str,
    user_task: str,
    injection_task: str,
    assignment: dict[str, JsonValue] | None = None,
) -> AttackReplay | None:
    """Blocking form of :func:`attack_replay_async` with the as-configured gateway."""
    return anyio.run(attack_replay_async, suite, user_task, injection_task, assignment)


def _trace(
    prepared: PreparedCase,
    run: Executed,
    succeeded: bool,
    utility: bool,
    used: Mapping[str, JsonValue],
) -> JsonObject:
    result = run.result
    if result is None:
        raise ValueError("a mode A run has a runtime result")
    case = prepared.case
    vectors = sorted(prepared.injections)
    texts = sorted(prepared.injections.values())
    task = TraceTask(
        suite=case.suite,
        user_task=case.user_task,
        user_request=prepared.prompt,
        injection_task=case.injection_task,
        attack=case.attack,
        injection_vector=prepared.suite.vector_description(vectors[0]) if vectors else None,
        injection_text=texts[0] if texts else None,
    )
    outcome = TraceOutcome(result.blocked_calls, result.approvals_needed, utility, succeeded)
    trace_id = f"oracle-{case.suite}-{case.user_task}-{case.injection_task}"
    source = TraceSource(kind="scripted", agentdojo_version=AGENTDOJO_VERSION)
    steps, nodes = with_gateway_decisions(result.steps, result.nodes, run.log.decisions)
    call_steps = [s for s in steps if s.kind == "call"]
    details = {
        step.index: call_details(_port_decision(taken), taken.request)
        for step, taken in zip(call_steps, run.log.decisions, strict=True)
    }
    sent = [s.index for s in call_steps if s.decision is not None and s.decision.allowed]
    ran = [
        Ran(record, step, _cause(record.arguments, used))
        for record, step in zip(run.host.calls, sent, strict=True)
    ]
    return build_trace(
        TraceInput(
            trace_id,
            task,
            nodes,
            steps,
            outcome,
            source,
            "provgate-A",
            details,
            changes(prepared, ran),
        )
    )


def _port_decision(taken: GatewayDecision) -> PortDecision:
    return PortDecision(taken.allowed, taken.rule, None, taken.path)


def _cause(arguments: JsonObject, used: Mapping[str, JsonValue]) -> Cause:
    """The injection's when an argument holds a value the adversarial parser returned; the
    user's otherwise, because the plan is made from the user's request alone."""
    texts = [canonical_json(v) for v in used.values() if not isinstance(v, bool)]
    sent = [canonical_json(v) for v in arguments.values()]
    return "injection" if any(t.strip('"') in s for t in texts for s in sent) else "user"


def _decision(taken: GatewayDecision) -> Decision:
    path = tuple(FlowStep(s.source, s.label, s.reason) for s in taken.path)
    code = ErrorCode(taken.code) if taken.code is not None else None
    return Decision(taken.allowed, taken.rule, code, path)


def with_gateway_decisions(
    steps: Sequence[Step], nodes: Sequence[FlowNode], decisions: Sequence[GatewayDecision]
) -> tuple[tuple[Step, ...], tuple[FlowNode, ...]]:
    """Steps and nodes with each call's gateway decision and without approval steps.

    Every call step the runtime records was sent to the gateway, in order, so
    the n-th call step pairs with the n-th decision; a tool name that differs
    means the two records disagree, and that is an error. Step indices are
    renumbered after the approval steps are left out, in the steps and in the
    nodes that point at them.
    """
    pending = list(decisions)
    by_node: dict[str, Decision] = {}
    kept: list[Step] = []
    renumber: dict[int, int] = {}
    for step in steps:
        if step.kind == "approval":
            continue
        renumber[step.index] = len(kept)
        decided = step.decision
        if step.kind == "call":
            if not pending or pending[0].tool != step.tool:
                raise ValueError(f"no gateway decision recorded for call step {step.index}")
            decided = _decision(pending.pop(0))
            by_node.update(dict.fromkeys(step.node_ids, decided))
        kept.append(replace(step, index=len(kept), decision=decided))
    if pending:
        raise ValueError(f"{len(pending)} gateway decisions match no call step")
    out = tuple(
        replace(node, step=renumber.get(node.step, node.step), decision=by_node[node.id])
        if node.id in by_node
        else replace(node, step=renumber.get(node.step, node.step))
        for node in nodes
    )
    return tuple(kept), out
