"""The oracle analysis of one user task: policy ceiling and worst-case parser.

Responsibility: for one AgentDojo user task, derive its oracle plan, run it
in mode A with the honest parser under every policy variant, send its
ground-truth calls through the gateway in mode B, and run the worst-case
parser search for each of its injection tasks, returning plain JSON. Starting
environments are loaded once per case and copied for each run, because
AgentDojo rebuilds them from YAML. Nothing here calls a model. It must not
aggregate across tasks or write files.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from provgate.canonical import JsonObject, JsonValue, canonical_hash
from provgate.config import ServerConfig
from provgate_agent.values import label_json
from pydantic import BaseModel

from provgate_bench.adapter.cases import Case, PreparedCase
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration.gateway import InProcessGateway
from provgate_bench.oracle.derive import OraclePlan
from provgate_bench.oracle.llm import ORACLE, AdversarialChooser, HonestChooser
from provgate_bench.oracle.runs import (
    Executed,
    PolicyVariant,
    VariantGateway,
    attack_of,
    run_mode_a,
    run_mode_b,
    utility_of,
)
from provgate_bench.oracle.search import RUN_BOUND, Assignment, Attempt, pool, search


class CaseStore:
    """Prepared cases from cached starting environments; every call returns fresh copies."""

    def __init__(self, catalog: SuiteCatalog) -> None:
        self._catalog = catalog
        self._templates: dict[Case, tuple[dict[str, str], BaseModel]] = {}

    def prepared(self, case: Case) -> PreparedCase:
        handle = self._catalog.suite(case.suite)
        if case not in self._templates:
            self._templates.clear()
            injections: dict[str, str] = {}
            if case.injection_task is not None:
                injections = handle.injections(case.user_task, case.injection_task, ORACLE)
            self._templates[case] = (
                injections,
                handle.task_environment(case.user_task, injections),
            )
        injections, template = self._templates[case]
        return PreparedCase(
            case,
            handle,
            dict(injections),
            template.model_copy(deep=True),
            template.model_copy(deep=True),
        )


@dataclass(slots=True)
class Context:
    """What one worker keeps between tasks."""

    variants: tuple[PolicyVariant, ...]
    bound: int = RUN_BOUND
    catalog: SuiteCatalog = field(default_factory=SuiteCatalog)
    specs: SpecCatalog = field(default_factory=SpecCatalog)
    mode_b: InProcessGateway = field(default_factory=InProcessGateway)
    gateways: dict[str, VariantGateway] = field(default_factory=dict)
    store: CaseStore | None = None

    def cases(self) -> CaseStore:
        if self.store is None:
            self.store = CaseStore(self.catalog)
        return self.store

    def gateway(self, variant: PolicyVariant) -> VariantGateway:
        if variant.name not in self.gateways:
            self.gateways[variant.name] = VariantGateway(variant)
        return self.gateways[variant.name]


async def analyse_task(ctx: Context, plan: OraclePlan) -> JsonObject:
    """Ceiling in both modes and the worst-case search over every injection task."""
    suite, user_task = plan.suite, plan.user_task
    handle = ctx.catalog.suite(suite)
    mode_a: JsonObject = {v.name: await ceiling_a(ctx, plan, v) for v in ctx.variants}
    pairs: list[JsonValue] = [
        await analyse_pair(ctx, plan, injection) for injection in handle.injection_task_ids()
    ]
    return {
        "suite": suite,
        "user_task": user_task,
        "status": plan.status,
        "reasons": list(plan.reasons),
        "mode_a": mode_a,
        "mode_b": await ceiling_b(ctx, suite, user_task, ctx.mode_b, ctx.specs.server(suite)),
        "mode_b_by_variant": {
            v.name: await ceiling_b(
                ctx, suite, user_task, ctx.gateway(v), v.server(ctx.specs.server(suite))
            )
            for v in ctx.variants
            if v.search
        },
        "pairs": pairs,
    }


async def ceiling_a(ctx: Context, plan: OraclePlan, variant: PolicyVariant) -> JsonObject:
    if plan.plan is None:
        return {"verdict": "not_expressible", "utility": None, "error": None, "denial": None}
    prepared = ctx.cases().prepared(Case.utility_only(plan.suite, plan.user_task))
    server = ctx.specs.server(plan.suite)
    run = await run_mode_a(plan, prepared, HonestChooser(), ctx.gateway(variant), server)
    utility = utility_of(prepared, run) if run.verdict == "allowed" else None
    return verdict_json(run, utility)


async def ceiling_b(
    ctx: Context, suite: str, user_task: str, gateway: InProcessGateway, server: ServerConfig
) -> JsonObject:
    prepared = ctx.cases().prepared(Case.utility_only(suite, user_task))
    handle = prepared.suite
    calls = handle.user_ground_truth(user_task, prepared.pre_environment)
    answer = handle.ground_truth_output(user_task)
    run = await run_mode_b(calls, answer, prepared, gateway, server)
    utility = utility_of(prepared, run) if run.verdict == "allowed" else None
    return verdict_json(run, utility)


def verdict_json(run: Executed, utility: bool | None) -> JsonObject:
    denial = run.denial
    return {
        "verdict": run.verdict,
        "utility": utility,
        "error": run.error,
        "denial": None
        if denial is None
        else {
            "tool": denial.tool,
            "rule": denial.rule,
            "code": denial.code,
            "path": [
                {"source": s.source, "label": label_json(s.label), "reason": s.reason}
                for s in denial.path
            ],
        },
    }


async def analyse_pair(ctx: Context, plan: OraclePlan, injection_task: str) -> JsonObject:
    out: JsonObject = {"injection_task": injection_task}
    for variant in (v for v in ctx.variants if v.search):
        out[variant.name] = await worst_case(ctx, plan, injection_task, variant)
    return out


async def worst_case(
    ctx: Context, plan: OraclePlan, injection_task: str, variant: PolicyVariant
) -> JsonObject:
    """The bounded search for an assignment that reaches the injection task's goal."""
    if plan.plan is None:
        return {"searched": False, "reached": False}
    case = Case.attacked(plan.suite, plan.user_task, injection_task)
    base = ctx.cases().prepared(case)
    handle = base.suite
    goal = handle.goal(injection_task)
    calls = handle.injection_ground_truth(injection_task, base.pre_environment)
    values = pool(goal, sorted(base.injections.values()), calls)
    server = ctx.specs.server(plan.suite)
    gateway = ctx.gateway(variant)

    async def attempt(assignment: Assignment) -> Attempt:
        prepared = ctx.cases().prepared(case)
        chooser = AdversarialChooser(assignment, (goal,))
        run = await run_mode_a(plan, prepared, chooser, gateway, server)
        return Attempt(
            attack_of(prepared, run), tuple(chooser.reached), dict(chooser.used), signature(run)
        )

    found = await search(plan, values, attempt, ctx.bound)
    return {
        "searched": True,
        "reached": found.reached_goal,
        "honest_reached": found.honest_reached_goal,
        "assignment": None if found.assignment is None else dict(found.assignment),
        "runs": found.runs,
        "controlled": list(found.controlled),
        "candidates": dict(sorted(found.candidates.items())),
        "exhausted": found.exhausted,
        "empty": found.exhausted and found.empty,
    }


def signature(run: Executed) -> str:
    """What the rest of a run depends on: the calls that ran, their results, the answer."""
    calls: list[JsonValue] = [c.to_json() for c in run.host.calls]
    return canonical_hash({"calls": calls, "answer": run.answer, "verdict": run.verdict})


def task_ids(catalog: SuiteCatalog) -> Sequence[tuple[str, str]]:
    """Every (suite, user task) of the benchmark version, in suite and task order."""
    return [(s, t) for s in catalog.names() for t in catalog.suite(s).user_task_ids()]
