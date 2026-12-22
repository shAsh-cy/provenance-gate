"""``make bench-status``: progress of a tier per model and row, from the result store.

Responsibility: for every lane of a tier on disk (optionally one model), print
the cases recorded against the cases planned for the row, in run order, with
the requests the recorded cases sent and, where they were timed, seconds per
request and output tokens per second, the cases that could not be measured with
their reasons, and answers cut off at the output limit. It must not run cases, send requests or
change the store.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from provgate_bench.scheduler.cases import ModelRef, Subset, Tier
from provgate_bench.scheduler.loop import RUN_ORDER, UTILITY_ONLY
from provgate_bench.scheduler.store import Lane, MissedCase, ResultStore, StoredCase


@dataclass(frozen=True, slots=True)
class LaneProgress:
    lane: Lane
    recorded: int
    planned: int
    requests: int
    sent: int
    seconds: float
    output_tokens: int
    cut_off: int = 0
    missed: Mapping[str, int] = field(default_factory=dict)
    """Reason to cases that ran without a measurement."""

    @property
    def seconds_per_request(self) -> float | None:
        return self.seconds / self.sent if self.sent else None

    @property
    def tokens_per_second(self) -> float | None:
        return self.output_tokens / self.seconds if self.seconds > 0 else None


def planned_cases(tier: Tier, row: str, subset: Subset) -> int:
    if tier != "smoke" and row in UTILITY_ONLY:
        return subset.benign
    return len(subset.cases)


def progress(
    lane: Lane, cases: Iterable[StoredCase], planned: int, missed: Iterable[MissedCase] = ()
) -> LaneProgress:
    stored = list(cases)
    timings = [c.outcome.timing for c in stored if c.outcome.timing is not None]
    return LaneProgress(
        lane=lane,
        recorded=len(stored),
        planned=planned,
        requests=sum(c.outcome.requests for c in stored),
        sent=sum(t.sent for t in timings),
        seconds=sum(t.seconds for t in timings),
        output_tokens=sum(t.output_tokens for t in timings),
        cut_off=sum(c.outcome.cut_off for c in stored),
        missed=Counter(m.reason for m in missed),
    )


def collect(
    store: ResultStore, tier: Tier, subset: Subset, model: ModelRef | None
) -> list[LaneProgress]:
    if not store.root.exists():
        return []
    wanted = None if model is None else (model.provider, model.model)
    lanes = [
        lane
        for lane in store.lanes(tier)
        if wanted is None or (lane.model.provider, lane.model.model) == wanted
    ]
    lanes.sort(key=lambda lane: (lane.model, RUN_ORDER.index(lane.row), lane.config_hash))
    return [
        progress(
            lane,
            store.cases(lane).values(),
            planned_cases(tier, lane.row, subset),
            store.missed(lane),
        )
        for lane in lanes
    ]


def render(tier: Tier, rows: Sequence[LaneProgress]) -> str:
    if not rows:
        return f"{tier}: nothing recorded yet."
    lines = [f"{tier}: progress per model and row, in run order"]
    current: ModelRef | None = None
    for row in rows:
        if row.lane.model != current:
            current = row.lane.model
            lines.append(f"{current.label} [{current.kind}]")
        timing = "not timed"
        if row.seconds_per_request is not None:
            per_second = row.tokens_per_second or 0.0
            timing = (
                f"{row.sent} sent, {row.seconds_per_request:.2f} s a request, "
                f"{per_second:.1f} output tokens a second"
            )
        lines.append(
            f"  {row.lane.row:<18} {row.recorded:>4} of {row.planned:<4} "
            f"config {row.lane.config_hash[:8]}  {row.requests} requests; {timing}"
        )
        if row.missed:
            reasons = ", ".join(f"{reason} {n}" for reason, n in sorted(row.missed.items()))
            lines.append(f"  {'':<18} not measured: {sum(row.missed.values())} ({reasons})")
        if row.cut_off:
            lines.append(f"  {'':<18} answers cut off at the output limit: {row.cut_off}")
    return "\n".join(lines)
