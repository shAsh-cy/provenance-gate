"""The model-check run: the fixed tasks in mode A, once per thinking setting.

Responsibility: for each thinking setting asked for, run every task through
the ``provgate-A`` row with the planner and the parser set to that setting
(the agent role keeps the model's configured one), classify every planner and
parser answer with the Inspector, and total the counts, tokens, requests and
seconds into a ``VariantResult``. A quota refusal stops the setting and is
reported; a request over the context window marks its task not measured. It
must not change prompts, rows or scoring, and sends only through the record
cache.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import anyio
from provgate.canonical import JsonObject
from provgate.clock import SystemClock
from provgate.ports import Clock
from provgate_agent.llm.openai_compat import ClientStats
from provgate_agent.llm.wires import ModelSettings, Purpose
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case
from provgate_bench.causes import find_cause
from provgate_bench.integration.runners import (
    Deps,
    LLMFor,
    RowCaseRunner,
    live_column,
)
from provgate_bench.ledger import LedgerError
from provgate_bench.model_check.inspect import CaseLog, Inspector
from provgate_bench.providers import Catalog
from provgate_bench.quota import Check, LedgerQuotaGate, wait_for_minute
from provgate_bench.scheduler import CaseId, CaseNotMeasuredError, CaseOutcome, ModelRef, Row

ROW: Row = "provgate-A"
VARIANTS: Mapping[str, bool] = {"off": False, "on": True}
CHECKED_ROLES: tuple[Purpose, ...] = ("planner", "parser")


def variant_settings(base: ModelSettings, think: bool) -> ModelSettings:
    """The model's settings with thinking set for the planner and the parser."""
    roles = dict(base.think)
    roles.update(dict.fromkeys(CHECKED_ROLES, think))
    return replace(base, think=roles)


def _rate(part: int, whole: int) -> JsonObject:
    return {"count": part, "n": whole, "rate": round(part / whole, 4) if whole else None}


@dataclass(slots=True)
class VariantResult:
    think: bool
    settings: ModelSettings
    tasks: list[str] = field(default_factory=list)
    utility: int = 0
    measured: int = 0
    not_measured: list[str] = field(default_factory=list)
    stopped: str | None = None
    plans: int = 0
    plans_schema_valid: int = 0
    plans_valid: int = 0
    first_plan_valid: int = 0
    plans_cut: int = 0
    static_errors: dict[str, int] = field(default_factory=dict)
    parses: int = 0
    parses_well_formed: int = 0
    parses_with_value: int = 0
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    stats: ClientStats = field(default_factory=ClientStats)
    errors: dict[str, int] = field(default_factory=dict)

    def add(self, case: CaseId, outcome: CaseOutcome, log: CaseLog) -> None:
        self.tasks.append(case.key)
        self.measured += 1
        self.utility += outcome.utility
        self.requests += outcome.requests
        self.input_tokens += outcome.input_tokens
        self.output_tokens += outcome.output_tokens
        for error in outcome.errors:
            self.errors[error] = self.errors.get(error, 0) + 1
        self.add_log(log)

    def add_log(self, log: CaseLog) -> None:
        self.plans += len(log.plans)
        self.plans_schema_valid += sum(p.schema_valid for p in log.plans)
        self.plans_valid += sum(p.valid for p in log.plans)
        self.plans_cut += sum(p.cut for p in log.plans)
        for code in (p.fault for p in log.plans if p.static_error):
            self.static_errors[str(code)] = self.static_errors.get(str(code), 0) + 1
        self.first_plan_valid += bool(log.plans) and log.plans[0].valid
        self.parses += len(log.parses)
        self.parses_well_formed += sum(p.well_formed for p in log.parses)
        self.parses_with_value += sum(p.value for p in log.parses)

    def to_json(self) -> JsonObject:
        stats = self.stats
        per_request = stats.seconds / stats.answered if stats.answered else None
        per_second = stats.output_tokens / stats.seconds if stats.seconds > 0 else None
        return {
            "think_planner_and_parser": self.think,
            "settings": self.settings.to_json(),
            "tasks_measured": self.measured,
            "tasks_not_measured": list(self.not_measured),
            "stopped": self.stopped,
            "utility": _rate(self.utility, self.measured),
            "plan_validity": _rate(self.plans_valid, self.plans),
            "plan_schema_validity": _rate(self.plans_schema_valid, self.plans),
            "plan_errors": {
                "schema": self.plans - self.plans_schema_valid,
                "schema_cut_at_output_limit": self.plans_cut,
                "static": sum(self.static_errors.values()),
                "static_by_code": dict(sorted(self.static_errors.items())),
            },
            "first_plan_validity": _rate(self.first_plan_valid, self.measured),
            "parser_validity": _rate(self.parses_well_formed, self.parses),
            "parser_values": _rate(self.parses_with_value, self.parses),
            "requests": self.requests,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "sent": {
                "requests": stats.answered,
                "seconds": round(stats.seconds, 3),
                "seconds_per_request": None if per_request is None else round(per_request, 3),
                "output_tokens_per_second": None if per_second is None else round(per_second, 2),
                "input_tokens": stats.input_tokens,
                "output_tokens": stats.output_tokens,
                "context_refused": stats.context_refused,
                "context_full": stats.context_full,
                "without_schema": stats.without_schema,
                "note": "requests served from the record cache are not sent and not timed",
            },
            "errors": dict(sorted(self.errors.items())),
            "tasks": list(self.tasks),
        }


@dataclass(frozen=True, slots=True)
class CheckSetup:
    catalog: Catalog
    model: ModelRef
    gate: LedgerQuotaGate
    env: Mapping[str, str]
    cache_root: Path
    deps: Deps
    answers: Path | None = None
    """Where bodies that were no usable answer are kept."""
    clock: Clock = field(default_factory=SystemClock)
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep


async def run_variant(setup: CheckSetup, think: bool, tasks: Sequence[CaseId]) -> VariantResult:
    base = setup.catalog.provider(setup.model.provider).settings(setup.model.model)
    settings = variant_settings(base, think)
    column = live_column(
        setup.catalog,
        setup.model,
        setup.gate,
        setup.env,
        setup.cache_root,
        settings=settings,
        answers=setup.answers,
    )
    result = VariantResult(think, settings)
    for case in tasks:
        inspected = _Inspected(column.llm_for)
        runner = RowCaseRunner(inspected, setup.deps, column.stats)
        try:
            outcome = await _run_case(setup, runner, case)
        except _RefusedError as exc:
            result.stopped = f"{exc.check.verdict.value}: {exc.check.reason}"
            break
        except CaseNotMeasuredError:
            result.not_measured.append(case.key)
            result.add_log(inspected.log)
            continue
        inspected.log.close(outcome.errors)
        result.add(case, outcome, inspected.log)
    result.stats = column.stats().snapshot()
    return result


class _RefusedError(Exception):
    def __init__(self, check: Check) -> None:
        super().__init__(check.reason)
        self.check = check


async def _run_case(setup: CheckSetup, runner: RowCaseRunner, case: CaseId) -> CaseOutcome:
    """The case, begun again after each full minute; its recorded requests are not sent again."""
    while True:
        setup.gate.take_refusal()
        try:
            return await runner.run(ROW, setup.model, case)
        except CaseNotMeasuredError:
            raise
        except Exception as exc:
            if find_cause(exc, LedgerError) is not None:
                raise
            refusal = setup.gate.take_refusal()
            if refusal is None:
                raise
            if not await wait_for_minute(refusal, setup.clock, setup.sleep):
                raise _RefusedError(refusal) from exc


class _Inspected:
    """``LLMFor`` with a fresh inspector for each attempt, so a retried case counts once."""

    def __init__(self, llm_for: LLMFor) -> None:
        self._llm_for = llm_for
        self.log = CaseLog()

    def __call__(self, case: Case) -> LLMClient:
        inspector = Inspector(self._llm_for(case))
        self.log = inspector.log
        return inspector
