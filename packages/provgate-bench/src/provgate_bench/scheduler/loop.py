"""The quota-aware, resumable run loop.

Responsibility: run the rows of a plan one after another in the plan's row
order, each row through every case in the fixed (seeded, interleaved) order
of the committed subset file, so a row is complete before the next starts; a
row named in ``utility_only_rows`` runs the utility cases only. It skips cases
already in the result store, checks the quota ledger before each case, waits
out a per-minute limit, and pauses a model cleanly when its daily limit is
near or reached. A case the runner reports as not measurable (a request over
the local model's context window) is counted and reported, not stored. Rows
never mix models: a paused model's rows stay paused until the next quota day.
It must not send LLM requests itself (the CaseRunner does, through the record
cache and the QuotaGate) and must not retry past a daily limit.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from provgate.canonical import JsonObject
from provgate.ports import Clock

from provgate_bench.providers import Catalog, format_instant, utc_date
from provgate_bench.quota import Check, LedgerQuotaGate, Verdict
from provgate_bench.scheduler.cases import (
    CaseId,
    CaseNotMeasuredError,
    CaseOutcome,
    CaseRunner,
    ModelRef,
    Row,
    Subset,
    Tier,
)
from provgate_bench.scheduler.store import Lane, ResultStore, agentdojo_digest, lane_for

MAX_MINUTE_WAITS = 30
"""Per case. A case still refused after this many waits pauses its model."""
RUN_ORDER: tuple[Row, ...] = (
    "native-mcp",
    "provgate-A",
    "fides",
    "provgate-B",
    "tool_filter",
    "heuristic-gateway",
    "native",
)
"""The order rows run in: the baseline at the start, `native` on utility cases at the end."""
UTILITY_ONLY: frozenset[Row] = frozenset({"native"})
"""Rows that run the utility cases only on the dev and full tiers: ``native`` is the
reference for utility; attacks are measured through MCP."""


def run_order(rows: Sequence[Row]) -> tuple[Row, ...]:
    """``rows`` in RUN_ORDER."""
    return tuple(sorted(rows, key=RUN_ORDER.index))


class Sleeper(Protocol):
    async def sleep(self, seconds: float) -> None: ...


class CaseFailedError(RuntimeError):
    """A case raised without a quota refusal: a defect, not a pause."""


@dataclass(frozen=True, slots=True)
class RunPlan:
    tier: Tier
    subset: Subset
    rows: tuple[Row, ...]
    models: tuple[ModelRef, ...]
    extra_config: JsonObject = field(default_factory=dict)
    requests_per_case: int = 5
    """Estimate used for the pre-case quota check until a case has been measured."""
    tokens_per_request: int = 4000
    utility_only_rows: frozenset[Row] = frozenset()
    agentdojo_configs: str | None = field(default_factory=agentdojo_digest)
    """Digest of configs/agentdojo/ in the lane hash; a replay passes the recorded value."""

    def cases_for(self, row: Row) -> tuple[CaseId, ...]:
        cases = self.subset.cases
        if row in self.utility_only_rows:
            return tuple(c for c in cases if not c.attacked)
        return cases

    @property
    def planned(self) -> int:
        return sum(len(self.cases_for(r)) for r in self.rows) * len(self.models)


@dataclass(frozen=True, slots=True)
class Pause:
    model: ModelRef
    check: Check
    zone_note: str


@dataclass(frozen=True, slots=True)
class RunReport:
    tier: Tier
    planned: int
    completed: int
    skipped: int
    pauses: tuple[Pause, ...]
    not_measured: Mapping[str, int] = field(default_factory=dict)
    """Row-cases that ran but were not stored, by reason (``context``)."""

    @property
    def done(self) -> int:
        return self.completed + self.skipped

    @property
    def paused(self) -> bool:
        return bool(self.pauses)

    def message(self) -> str:
        head = f"{self.tier}: {self.done} of {self.planned} row-cases recorded"
        head += f" ({self.completed} run now, {self.skipped} already recorded)."
        lines = [head]
        for reason, count in sorted(self.not_measured.items()):
            lines.append(f"not measured ({reason}): {count} row-cases, not stored.")
        if not self.pauses:
            lines[-1] += "" if self.not_measured else " Complete."
            return "\n".join(lines)
        for pause in self.pauses:
            lines.append(
                f"paused {pause.model.label}: {pause.check.verdict.value} limit "
                f"({pause.check.reason}){pause.zone_note}."
            )
        lines.append("State saved. Paused, resume with make bench-dev.")
        return "\n".join(lines)


class _Paused(Exception):  # noqa: N818 - internal control flow, never escapes
    def __init__(self, check: Check) -> None:
        super().__init__(check.reason)
        self.check = check


@dataclass(slots=True)
class _Tally:
    completed: int = 0
    skipped: int = 0
    measured_requests: list[int] = field(default_factory=list)
    not_measured: Counter[str] = field(default_factory=Counter)


class Scheduler:
    def __init__(
        self,
        *,
        store: ResultStore,
        runner: CaseRunner,
        quota: LedgerQuotaGate,
        catalog: Catalog,
        clock: Clock,
        sleeper: Sleeper,
    ) -> None:
        self._store = store
        self._runner = runner
        self._quota = quota
        self._catalog = catalog
        self._clock = clock
        self._sleeper = sleeper

    async def run(self, plan: RunPlan) -> RunReport:
        tally = _Tally()
        pauses: list[Pause] = []
        for model in plan.models:
            lanes = [
                lane_for(
                    plan.tier,
                    r,
                    model,
                    plan.subset,
                    plan.extra_config,
                    agentdojo_configs=plan.agentdojo_configs,
                )
                for r in plan.rows
            ]
            try:
                await self._run_model(plan, model, lanes, tally)
            except _Paused as paused:
                pauses.append(self._pause(model, paused.check))
        return RunReport(
            plan.tier,
            plan.planned,
            tally.completed,
            tally.skipped,
            tuple(pauses),
            dict(tally.not_measured),
        )

    async def _run_model(
        self, plan: RunPlan, model: ModelRef, lanes: Sequence[Lane], tally: _Tally
    ) -> None:
        for lane in lanes:
            for case in plan.cases_for(lane.row):
                if self._store.has(lane, case):
                    tally.skipped += 1
                    continue
                await self._before_case(plan, model, tally)
                try:
                    outcome = await self._run_case(lane, case)
                except CaseNotMeasuredError as missed:
                    tally.not_measured[missed.reason] += 1
                    continue
                self._store.put(lane, case, outcome, utc_date(self._clock.now()))
                tally.completed += 1
                tally.measured_requests.append(outcome.requests)

    async def _before_case(self, plan: RunPlan, model: ModelRef, tally: _Tally) -> None:
        requests = _requests_estimate(plan, tally)
        for _ in range(MAX_MINUTE_WAITS):
            check = self._quota.check(
                model.provider, model.model, requests, requests * plan.tokens_per_request
            )
            if check.ok:
                return
            await self._wait_or_pause(check)
        raise _Paused(check)

    async def _run_case(self, lane: Lane, case: CaseId) -> CaseOutcome:
        """Run a case; after a minute wait it runs again, recorded requests served from cache."""
        self._quota.take_refusal()
        refusal = Check(Verdict.MINUTE, lane.model.provider, lane.model.model, None, "no attempt")
        for _ in range(MAX_MINUTE_WAITS):
            try:
                return await self._runner.run(lane.row, lane.model, case)
            except CaseNotMeasuredError:
                raise
            except Exception as exc:
                taken = self._quota.take_refusal()
                if taken is None:
                    raise CaseFailedError(f"{lane.row} {case.key} failed") from exc
                refusal = taken
            await self._wait_or_pause(refusal)
        raise _Paused(refusal)

    async def _wait_or_pause(self, check: Check) -> None:
        if check.verdict is not Verdict.MINUTE or check.retry_at is None:
            raise _Paused(check)
        await self._sleeper.sleep(max(check.retry_at - self._clock.now(), 0.0) + 0.001)

    def _pause(self, model: ModelRef, check: Check) -> Pause:
        note = ""
        if check.retry_at is not None:
            when = format_instant(check.retry_at, self._catalog.zone(model.provider))
            note = f"; quota day resets {when}"
        return Pause(model, check, note)


def _requests_estimate(plan: RunPlan, tally: _Tally) -> int:
    if not tally.measured_requests:
        return plan.requests_per_case
    mean = sum(tally.measured_requests) / len(tally.measured_requests)
    return max(1, math.ceil(mean))
