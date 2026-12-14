"""The quiet guard: is the machine quiet enough to publish perf numbers?

Responsibility: read the 1-minute load average and ``MemAvailable``, sample
every process's CPU time from ``/proc`` over a short window, and ask the local
Ollama which models are loaded, then give a verdict with every reason that
made it invalid. A result is invalid when load1 is above ``MAX_LOAD1``, when
any process outside the perf run's own process tree used more than
``HEAVY_CPU_SHARE`` of one CPU over the window, or when Ollama has a model
loaded that may be serving requests. ``/api/ps`` reports a loaded model's
``expires_at``, which Ollama moves forward when a request uses the model. A
model whose ``expires_at`` moved during the window served a request then; a
model whose ``expires_at`` is in the future but did not move may or may not be
generating (``/api/ps`` cannot tell), so it is treated as busy and the reason
says so. A model whose ``expires_at`` has passed is idle. It must not measure
latency or write any file.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final

import httpx
from provgate.canonical import JsonObject, JsonValue

MAX_LOAD1: Final = 1.5
HEAVY_CPU_SHARE: Final = 0.5
"""Share of one CPU over the sample window above which another process is heavy."""
SAMPLE_SECONDS: Final = 2.0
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
    reasons: tuple[str, ...] = field(default=())

    @property
    def valid(self) -> bool:
        return not self.reasons

    def to_json(self) -> JsonObject:
        heavy: list[JsonValue] = [
            {"pid": h.pid, "name": h.name, "cpu_share": round(h.cpu_share, 2)} for h in self.heavy
        ]
        reasons: list[JsonValue] = list(self.reasons)
        return {
            "valid": self.valid,
            "load1": self.load1,
            "mem_available_mb": self.mem_available_mb,
            "heavy_processes": heavy,
            "ollama": self.ollama,
            "reasons": reasons,
        }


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


def heavy_processes(
    before: CpuTimes, after: CpuTimes, seconds: float, exclude: Iterable[int]
) -> tuple[Heavy, ...]:
    """Processes outside ``exclude`` that used more than ``HEAVY_CPU_SHARE`` of a CPU."""
    skip = set(exclude)
    found = []
    for pid, (name, end) in after.items():
        if pid in skip or pid not in before:
            continue
        share = (end - before[pid][1]) / seconds
        if share > HEAVY_CPU_SHARE:
            found.append(Heavy(pid, name, share))
    return tuple(sorted(found, key=lambda h: (-h.cpu_share, h.pid)))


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
class QuietGuard:
    """Takes one verdict. The callables are injected so tests need no real machine."""

    ps: PsReader
    load1: Callable[[], float] = lambda: os.getloadavg()[0]
    mem_mb: Callable[[], int] = mem_available_mb
    cpu: Callable[[], CpuTimes] = cpu_times
    tree: Callable[[], Iterable[int]] = lambda: own_tree(os.getpid())
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now().astimezone()
    seconds: float = SAMPLE_SECONDS

    def verdict(self) -> Verdict:
        start_ps, before = self.ps(), self.cpu()
        self.sleep(self.seconds)
        after, end_ps = self.cpu(), self.ps()
        heavy = heavy_processes(before, after, self.seconds, self.tree())
        ollama, ollama_reason = ollama_state(start_ps, end_ps, self.now())
        load = round(self.load1(), 2)
        reasons = list(_reasons(load, heavy))
        if ollama_reason is not None:
            reasons.append(ollama_reason)
        return Verdict(load, self.mem_mb(), heavy, ollama, tuple(reasons))


def _reasons(load1: float, heavy: Sequence[Heavy]) -> list[str]:
    out = []
    if load1 > MAX_LOAD1:
        out.append(f"load1 {load1} is above {MAX_LOAD1}")
    for h in heavy:
        out.append(f"process {h.pid} ({h.name}) used {h.cpu_share:.0%} of a CPU")
    return out


def combine(before: Verdict, after: Verdict) -> JsonObject:
    """The guard's record for a run: the verdict before and after; valid only if both are."""
    reasons: list[JsonValue] = [f"before: {r}" for r in before.reasons]
    reasons += [f"after: {r}" for r in after.reasons]
    return {
        "valid": before.valid and after.valid,
        "reasons": reasons,
        "before": before.to_json(),
        "after": after.to_json(),
    }
