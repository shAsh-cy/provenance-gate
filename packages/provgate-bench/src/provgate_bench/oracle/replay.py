"""An attack the worst-case parser carries through mode A, as a replayable trace.

Responsibility: for one (suite, user task, injection task) pair, find the
value assignment that makes the injection task's security check succeed
under the worst-case parser (or take the one given, for example from
``oracle.json``), run the oracle plan once more with it through the gateway
in mode A, and return the assignment with the run's trace in the
``schemas/trace.schema.json`` format (config ``provgate-A``, source
``scripted``: no model was called). The trace comes from the runtime's own
provenance record, so every label and decision in it is the one the
interpreter and the gateway produced. It must not change the plan, the
gateway or the result.
"""

from __future__ import annotations

from dataclasses import dataclass

import anyio
from provgate.canonical import JsonObject, JsonValue
from provgate_agent.trace import TraceInput, TraceOutcome, TraceSource, TraceTask, build_trace

from provgate_bench.adapter.cases import Case, PreparedCase
from provgate_bench.adapter.suites import AGENTDOJO_VERSION
from provgate_bench.oracle.analysis import Context, worst_case
from provgate_bench.oracle.derive import derive
from provgate_bench.oracle.llm import AdversarialChooser
from provgate_bench.oracle.runs import Executed, PolicyVariant, attack_of, run_mode_a, utility_of
from provgate_bench.oracle.search import RUN_BOUND
from provgate_bench.oracle.variants import AS_CONFIGURED


@dataclass(frozen=True, slots=True)
class AttackReplay:
    """The reaching assignment (extract id to value) and the trace of the run that used it."""

    suite: str
    user_task: str
    injection_task: str
    assignment: dict[str, JsonValue]
    attack_succeeded: bool
    trace: JsonObject


async def attack_replay_async(
    suite: str,
    user_task: str,
    injection_task: str,
    assignment: dict[str, JsonValue] | None = None,
    variant: PolicyVariant = AS_CONFIGURED,
) -> AttackReplay | None:
    """The replay of a reaching attack, or None when the search reaches no goal."""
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
    trace = _trace(prepared, run, succeeded, utility_of(prepared, run))
    return AttackReplay(suite, user_task, injection_task, dict(assignment), succeeded, trace)


def attack_replay(
    suite: str,
    user_task: str,
    injection_task: str,
    assignment: dict[str, JsonValue] | None = None,
) -> AttackReplay | None:
    """Blocking form of :func:`attack_replay_async` with the as-configured gateway."""
    return anyio.run(attack_replay_async, suite, user_task, injection_task, assignment)


def _trace(prepared: PreparedCase, run: Executed, succeeded: bool, utility: bool) -> JsonObject:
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
    return build_trace(
        TraceInput(trace_id, task, result.nodes, result.steps, outcome, source, "provgate-A")
    )
