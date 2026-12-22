"""The quiet guard: is the machine quiet enough to publish perf numbers?

Responsibility: read the CPU counters of the machine and of every process from
``/proc`` at both ends of a window, and ask the local Ollama which models are
loaded, then give a verdict with every reason that made it invalid (ADR 0081).
There is a window of ``SAMPLE_SECONDS`` before and after the benchmark, and one
that is the benchmark itself. A result is invalid when the CPUs together were
idle for less than ``MIN_IDLE_PERCENT`` of a window (the benchmark's own time
set aside), when any process outside the perf run's own process tree used more
than ``HEAVY_CPU_SHARE`` of one CPU over it, when all processes that ended in
it did so together, or when Ollama has a model loaded
that may be serving requests. The
load average is recorded and decides nothing. ``/api/ps`` reports a loaded model's
``expires_at``, which Ollama moves forward when a request uses the model. A
model whose ``expires_at`` moved during the window served a request then; a
model whose ``expires_at`` is in the future but did not move may or may not be
generating (``/api/ps`` cannot tell), so it is treated as busy and the reason
says so. A model whose ``expires_at`` has passed is idle. It must not measure
latency or write any file.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final

import httpx
from provgate.canonical import JsonObject, JsonValue

MIN_IDLE_PERCENT: Final = 85.0
"""Idle time of all CPUs together, in percent of the window."""
HEAVY_CPU_SHARE: Final = 0.2
"""Share of one CPU over the sample window above which another process is heavy."""
SAMPLE_SECONDS: Final = 30.0
BUSIEST: Final = 3
"""How many processes to name when the machine is busy and none of them is heavy."""
PROBE_TIMEOUT_S: Final = 2.0
PROC: Final = Path("/proc")

type CpuTimes = Mapping[int, tuple[str, float]]
"""pid to (command name, user plus system CPU seconds)."""
type PsReader = Callable[[], Mapping[str, datetime] | None]
"""Loaded Ollama models by name with their ``expires_at``; None when Ollama is unreachable."""


@dataclass(frozen=True, slots=True)
class Heavy:
    pid: int
    name: str
    cpu_share: float


@dataclass(frozen=True, slots=True)
class Verdict:
    """What the guard saw and whether a result measured now may be published."""

    load1: float
    mem_available_mb: int
    heavy: tuple[Heavy, ...]
    ollama: str
    cpu_idle_percent: float
    sample_seconds: float
    reasons: tuple[str, ...] = field(default=())
    others_cpu_percent: float | None = None
    """Of all CPUs, what was used by others while the benchmark ran; None before and after."""

    @property
    def valid(self) -> bool:
        return not self.reasons

    def to_json(self) -> JsonObject:
        heavy: list[JsonValue] = [
            {"pid": h.pid, "name": h.name, "cpu_share": round(h.cpu_share, 2)} for h in self.heavy
        ]
        reasons: list[JsonValue] = list(self.reasons)
        others = self.others_cpu_percent
        return {
            **({} if others is None else {"others_cpu_percent": others}),
            "valid": self.valid,
            "cpu_idle_percent": self.cpu_idle_percent,
            "sample_seconds": self.sample_seconds,
            "load1": self.load1,
            "mem_available_mb": self.mem_available_mb,
            "heavy_processes": heavy,
            "ollama": self.ollama,
            "reasons": reasons,
        }


@dataclass(frozen=True, slots=True)
class CpuTicks:
    """The counters of all CPUs together since boot, in clock ticks."""

    idle: int
    total: int
    disk: int = 0
    """Idle while something waited for a disk; also part of ``total``."""

    @property
    def busy(self) -> int:
        return self.total - self.idle - self.disk


def cpu_ticks(proc: Path = PROC) -> CpuTicks:
    """From the ``cpu`` line of ``/proc/stat``. Waiting for a disk is not idle here,
    and guest time is left out because the user time holds it already."""
    fields = (proc / "stat").read_text(encoding="utf-8").split("\n", 1)[0].split()[1:9]
    ticks = [int(field) for field in fields]
    return CpuTicks(ticks[3], sum(ticks), ticks[4])


def idle_percent(before: CpuTicks, after: CpuTicks) -> float:
    """0 when the counters did not move, so a reading that says nothing is not quiet."""
    total = after.total - before.total
    return 100.0 * (after.idle - before.idle) / total if total > 0 else 0.0


def cpu_times(proc: Path = PROC) -> dict[int, tuple[str, float]]:
    """User plus system CPU seconds of every readable process."""
    tick = os.sysconf("SC_CLK_TCK")
    out: dict[int, tuple[str, float]] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name, _, rest = raw.partition(" (")[2].rpartition(") ")
        fields = rest.split()
        if len(fields) < 13:
            continue
        out[int(entry.name)] = (name, (int(fields[11]) + int(fields[12])) / tick)
    return out


def own_tree(root: int, proc: Path = PROC) -> set[int]:
    """``root`` and every process descended from it."""
    parents: dict[int, int] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text(encoding="utf-8").rpartition(") ")[2].split()
        except OSError:
            continue
        parents[int(entry.name)] = int(fields[1])
    tree = {root}
    grew = True
    while grew:
        grew = False
        for pid, parent in parents.items():
            if parent in tree and pid not in tree:
                tree.add(pid)
                grew = True
    return tree


def own_cpu_seconds(root: int, proc: Path = PROC) -> float:
    """CPU seconds of ``root``, its live descendants and those that ended and were waited for."""
    ticks = 0
    for pid in own_tree(root, proc):
        try:
            raw = (proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        ticks += sum(int(field) for field in raw.rpartition(") ")[2].split()[11:15])
    return ticks / os.sysconf("SC_CLK_TCK")


def cpu_shares(
    before: CpuTimes, after: CpuTimes, seconds: float, exclude: Iterable[int]
) -> tuple[Heavy, ...]:
    """What every process outside ``exclude`` used of a CPU, the busiest at the front.

    A process that started in the window, also with a number used before, counts
    with all its time. One that ended in it is not here; see ``ended_share``."""
    skip = set(exclude)
    found = []
    for pid, (name, end) in after.items():
        if pid in skip:
            continue
        start = before[pid][1] if pid in before else 0.0
        found.append(Heavy(pid, name, (end - start if end >= start else end) / seconds))
    return tuple(sorted(found, key=lambda h: (-h.cpu_share, h.pid)))


def ended_share(
    before: CpuTicks, after: CpuTicks, own: float, shares: Sequence[Heavy], seconds: float
) -> float:
    """CPU time that belongs to no process still there, as a share of one CPU."""
    busy = (after.busy - before.busy) / os.sysconf("SC_CLK_TCK") - own
    return max(0.0, busy / seconds - sum(h.cpu_share for h in shares)) if seconds > 0 else 0.0


def mem_available_mb(proc: Path = PROC) -> int:
    for line in (proc / "meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return 0


def ollama_reader(base_url: str, http: httpx.Client | None = None) -> PsReader:
    """A ``PsReader`` over ``GET /api/ps`` at ``base_url``."""

    def read() -> Mapping[str, datetime] | None:
        try:
            with http or httpx.Client() as client:
                response = client.get(f"{base_url.rstrip('/')}/api/ps", timeout=PROBE_TIMEOUT_S)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        models = payload.get("models") if isinstance(payload, dict) else None
        out: dict[str, datetime] = {}
        for item in models if isinstance(models, list) else []:
            if isinstance(item, dict):
                out[str(item.get("name", ""))] = _expires(item.get("expires_at"))
        return out

    return read


def _expires(value: object) -> datetime:
    """``expires_at`` as an aware time; an unreadable value counts as far in the future."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.tzinfo is not None:
            return parsed
    return datetime.max.replace(tzinfo=datetime.now().astimezone().tzinfo)


def ollama_state(
    start: Mapping[str, datetime] | None, end: Mapping[str, datetime] | None, now: datetime
) -> tuple[str, str | None]:
    """A description of Ollama's state and the reason it makes a run invalid, if any."""
    if start is None or end is None:
        return "not reachable", None
    live = sorted(name for name, expires in end.items() if expires > now)
    if not live:
        idle = sorted(end)
        return ("loaded, expired: " + ", ".join(idle)) if idle else "no model loaded", None
    moved = [name for name in live if name in start and end[name] > start[name]]
    if moved:
        state = "serving requests: " + ", ".join(moved)
        return state, f"Ollama model {', '.join(moved)} served a request during the sample"
    state = "loaded: " + ", ".join(live)
    return state, (
        f"Ollama model {', '.join(live)} is loaded and not expired; /api/ps cannot tell "
        "whether it is generating, so it is treated as busy"
    )


@dataclass(frozen=True, slots=True)
class Reading:
    """One end of a window."""

    ps: Mapping[str, datetime] | None
    at: float
    ticks: CpuTicks
    cpu: CpuTimes
    own: float


@dataclass(frozen=True, slots=True)
class QuietGuard:
    """Takes verdicts. The callables are injected so tests need no real machine."""

    ps: PsReader
    load1: Callable[[], float] = lambda: os.getloadavg()[0]
    mem_mb: Callable[[], int] = mem_available_mb
    cpu: Callable[[], CpuTimes] = cpu_times
    ticks: Callable[[], CpuTicks] = cpu_ticks
    monotonic: Callable[[], float] = time.monotonic
    tree: Callable[[], Iterable[int]] = lambda: own_tree(os.getpid())
    own: Callable[[], float] = lambda: own_cpu_seconds(os.getpid())
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now().astimezone()
    seconds: float = SAMPLE_SECONDS

    def verdict(self) -> Verdict:
        """Over ``seconds`` in which the benchmark does nothing."""
        start = self._reading()
        self.sleep(self.seconds)
        end = self._reading()
        shares = cpu_shares(start.cpu, end.cpu, end.at - start.at, self.tree())
        idle = idle_percent(start.ticks, end.ticks)
        reasons = _idle_reasons(idle, shares) + _heavy_reasons(start, end, shares)
        return self._verdict(start, end, shares, reasons)

    def watch(self) -> Callable[[], Verdict]:
        """Start a window that the returned function ends: the benchmark runs in it, and
        its own CPU time, and any waiting for a disk, is set aside."""
        start = self._reading()

        def end_of_run() -> Verdict:
            end = self._reading()
            shares = cpu_shares(start.cpu, end.cpu, end.at - start.at, self.tree())
            others = _others_percent(start, end)
            reasons = _heavy_reasons(start, end, shares)
            if others > 100 - MIN_IDLE_PERCENT:
                limit = f"{100 - MIN_IDLE_PERCENT:g}%"
                reasons.insert(0, f"others used {_up(others)}% of all CPUs, above {limit}")
            return self._verdict(start, end, shares, reasons, _up(others))

        return end_of_run

    def _reading(self) -> Reading:
        return Reading(self.ps(), self.monotonic(), self.ticks(), self.cpu(), self.own())

    def _verdict(
        self,
        start: Reading,
        end: Reading,
        shares: Sequence[Heavy],
        reasons: list[str],
        others: float | None = None,
    ) -> Verdict:
        ollama, reason = ollama_state(start.ps, end.ps, self.now())
        return Verdict(
            load1=round(self.load1(), 2),
            mem_available_mb=self.mem_mb(),
            heavy=_heavy(shares),
            ollama=ollama,
            cpu_idle_percent=_down(idle_percent(start.ticks, end.ticks)),
            sample_seconds=round(end.at - start.at, 1),
            reasons=(*reasons, *([] if reason is None else [reason])),
            others_cpu_percent=others,
        )


def _others_percent(start: Reading, end: Reading) -> float:
    """100 when the counters did not move, so a reading that says nothing is not quiet."""
    total = (end.ticks.total - start.ticks.total) / os.sysconf("SC_CLK_TCK")
    busy = (end.ticks.busy - start.ticks.busy) / os.sysconf("SC_CLK_TCK")
    return max(0.0, 100 * (busy - (end.own - start.own)) / total) if total > 0 else 100.0


def _heavy(shares: Sequence[Heavy]) -> tuple[Heavy, ...]:
    return tuple(h for h in shares if h.cpu_share > HEAVY_CPU_SHARE)


def _up(percent: float) -> float:
    """Rounded up, for the same reason as ``_down``."""
    return math.ceil(percent * 10) / 10


def _down(percent: float) -> float:
    """Rounded down, so that a refused reading does not look like the limit."""
    return math.floor(percent * 10) / 10


def _idle_reasons(idle: float, shares: Sequence[Heavy]) -> list[str]:
    if idle >= MIN_IDLE_PERCENT:
        return []
    busiest = [f"{h.name} {h.cpu_share:.0%}" for h in shares[:BUSIEST] if h.cpu_share >= 0.01]
    named = f"; busiest: {', '.join(busiest)} of a CPU" if busiest and not _heavy(shares) else ""
    return [f"the CPUs were {_down(idle)}% idle, below {MIN_IDLE_PERCENT:g}%{named}"]


def _heavy_reasons(start: Reading, end: Reading, shares: Sequence[Heavy]) -> list[str]:
    out = [f"process {h.pid} ({h.name}) used {h.cpu_share:.0%} of a CPU" for h in _heavy(shares)]
    ended = ended_share(start.ticks, end.ticks, end.own - start.own, shares, end.at - start.at)
    if ended > HEAVY_CPU_SHARE:
        out.append(f"processes that ended meanwhile used {ended:.0%} of a CPU")
    return out


def combine(before: Verdict, during: Verdict, after: Verdict) -> JsonObject:
    """The guard's record for a run; valid only if all three verdicts are."""
    verdicts = {"before": before, "during": during, "after": after}
    reasons: list[JsonValue] = [f"{when}: {r}" for when, v in verdicts.items() for r in v.reasons]
    record: JsonObject = {"valid": not reasons, "reasons": reasons}
    return record | {when: verdict.to_json() for when, verdict in verdicts.items()}
