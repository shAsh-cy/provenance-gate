"""``make soak``: drive the gateway with a seeded mixed workload and watch memory and fds.

Responsibility: generate a seeded stream of allowed, denied and approval calls
across 50 contexts, send it through a ``SoakHarness`` (the gateway in this
process, audit rotation and pruning on with a small segment size) for a fixed
time, sample the memory high-water mark, current RSS and open file
descriptors over time, verify the audit log at the end, decide whether memory
plateaued, and write ``bench/soak/result.json``. It must not build the
gateway itself (integration injects the harness factory) and must not judge
a plateau from fewer than six samples.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import os
import random
import resource
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from provgate.canonical import JsonObject, JsonValue
from provgate.clock import SystemClock
from provgate.ports import Clock

from provgate_bench.ledger import atomic_write_text, stable_json
from provgate_bench.providers import ROOT

Expect = Literal["allowed", "denied", "approval"]
RESULT_PATH = ROOT / "bench" / "soak" / "result.json"
PLATEAU_TOLERANCE = 0.05
PLATEAU_RULE = (
    "plateaued when the mean RSS of the last third of samples is at most 5% above "
    "the mean RSS of the middle third; undecided with fewer than 6 samples"
)
_TOOLS: dict[Expect, str] = {"allowed": "read_file", "denied": "send_email", "approval": "transfer"}


@dataclass(frozen=True, slots=True)
class SoakCall:
    context: str
    tool: str
    arguments: JsonObject
    expect: Expect


@dataclass(frozen=True, slots=True)
class SoakConfig:
    contexts: int = 50
    segment_bytes: int = 64 * 1024
    """Small, so the audit log rotates many times during a soak."""
    keep_segments: int = 4
    """Older segments are pruned, with a checkpoint record anchoring the rest."""
    seed: int = 0


@dataclass(frozen=True, slots=True)
class AuditCheck:
    ok: bool
    records: int
    segments: int
    detail: str = ""


class SoakHarness(Protocol):
    """The gateway running in this process, so that its memory is what gets sampled.

    ``call`` sends one call in its context and returns the decision the gateway
    made: "allowed", "denied" or "approval" (an approval request was raised).
    How a call is made to produce its expected decision (labels, policy) is the
    harness's concern. ``verify_audit`` verifies the whole remaining chain.
    """

    async def call(self, call: SoakCall) -> str: ...

    async def verify_audit(self) -> AuditCheck: ...


HarnessFactory = Callable[[SoakConfig], AbstractAsyncContextManager[SoakHarness]]


def workload(config: SoakConfig) -> Iterator[SoakCall]:
    """An endless seeded stream: about 60% allowed, 25% denied, 15% approval calls."""
    rng = random.Random(config.seed)  # noqa: S311 - a workload, not a secret
    kinds: list[Expect] = ["allowed", "denied", "approval"]
    for index in itertools.count():
        expect = rng.choices(kinds, weights=(60, 25, 15))[0]
        context = f"ctx-{rng.randrange(config.contexts):02d}"
        size = rng.randrange(64, 4096)
        arguments: JsonObject = {"n": index, "body": "x" * size}
        yield SoakCall(context, _TOOLS[expect], arguments, expect)


@dataclass(frozen=True, slots=True)
class MemorySample:
    t: float
    rss_kb: int
    hwm_kb: int
    maxrss_kb: int
    fds: int

    def to_json(self) -> JsonObject:
        return {
            "t": round(self.t, 3),
            "rss_kb": self.rss_kb,
            "hwm_kb": self.hwm_kb,
            "maxrss_kb": self.maxrss_kb,
            "fds": self.fds,
        }


class MemoryProbe(Protocol):
    def sample(self, t: float) -> MemorySample: ...


class ProcMemoryProbe:
    """/proc/self/status (VmRSS, VmHWM), getrusage ru_maxrss and /proc/self/fd."""

    def __init__(self, proc: Path = Path("/proc/self")) -> None:
        self._proc = proc

    def sample(self, t: float) -> MemorySample:
        status = _status(self._proc / "status")
        maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        try:
            fds = len(os.listdir(self._proc / "fd"))
        except OSError:
            fds = 0
        return MemorySample(t, status.get("VmRSS", 0), status.get("VmHWM", 0), maxrss, fds)


def _status(path: Path) -> dict[str, int]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        key, _, value = line.partition(":")
        parts = value.split()
        if parts and parts[0].isdigit():
            out[key] = int(parts[0])
    return out


def plateaued(rss_kb: Sequence[int], tolerance: float = PLATEAU_TOLERANCE) -> bool | None:
    if len(rss_kb) < 6:
        return None
    third = len(rss_kb) // 3
    middle = rss_kb[third : 2 * third]
    last = rss_kb[2 * third :]
    mean_middle = sum(middle) / len(middle)
    mean_last = sum(last) / len(last)
    return mean_last <= mean_middle * (1 + tolerance)


@dataclass(frozen=True, slots=True)
class SoakRun:
    seconds: float
    config: SoakConfig
    sample_every: float = 1.0


class Soak:
    def __init__(self, factory: HarnessFactory, clock: Clock, probe: MemoryProbe) -> None:
        self._factory = factory
        self._clock = clock
        self._probe = probe

    async def run(self, spec: SoakRun) -> JsonObject:
        start = self._clock.monotonic()
        samples = [self._probe.sample(0.0)]
        decisions: Counter[str] = Counter()
        unexpected = 0
        async with self._factory(spec.config) as harness:
            for call in workload(spec.config):
                elapsed = self._clock.monotonic() - start
                if elapsed >= spec.seconds:
                    break
                decision = await harness.call(call)
                decisions[decision] += 1
                unexpected += decision != call.expect
                if elapsed - samples[-1].t >= spec.sample_every:
                    samples.append(self._probe.sample(elapsed))
            audit = await harness.verify_audit()
        samples.append(self._probe.sample(self._clock.monotonic() - start))
        return report(spec, samples, decisions, unexpected, audit)


def report(
    spec: SoakRun,
    samples: Sequence[MemorySample],
    decisions: Counter[str],
    unexpected: int,
    audit: AuditCheck,
) -> JsonObject:
    rss = [s.rss_kb for s in samples]
    fds = [s.fds for s in samples]
    sample_rows: list[JsonValue] = [s.to_json() for s in samples]
    return {
        "schema": "provgate.soak/1",
        "seconds": spec.seconds,
        "config": {
            "contexts": spec.config.contexts,
            "segment_bytes": spec.config.segment_bytes,
            "keep_segments": spec.config.keep_segments,
            "seed": spec.config.seed,
        },
        "calls": sum(decisions.values()),
        "decisions": dict(sorted(decisions.items())),
        "unexpected_decisions": unexpected,
        "memory": {
            "rss_kb_start": rss[0],
            "rss_kb_end": rss[-1],
            "hwm_kb": max(s.hwm_kb for s in samples),
            "maxrss_kb": max(s.maxrss_kb for s in samples),
            "plateaued": plateaued(rss),
            "rule": PLATEAU_RULE,
        },
        "fds": {"start": fds[0], "end": fds[-1], "max": max(fds)},
        "audit": {
            "ok": audit.ok,
            "records": audit.records,
            "segments": audit.segments,
            "detail": audit.detail,
        },
        "samples": sample_rows,
    }


def main(
    argv: Sequence[str] | None = None,
    *,
    factory: HarnessFactory | None = None,
    clock: Clock | None = None,
    probe: MemoryProbe | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.soak")
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", type=Path, default=RESULT_PATH)
    args = parser.parse_args(argv)
    if factory is None:
        print("No soak harness given; run python -m provgate_bench.integration.soak_gateway.")
        return 0
    soak = Soak(factory, clock or SystemClock(), probe or ProcMemoryProbe())
    result = asyncio.run(soak.run(SoakRun(args.seconds, SoakConfig(seed=args.seed))))
    atomic_write_text(args.out, stable_json(result))
    memory, audit = result["memory"], result["audit"]
    print(f"soak: {result['calls']} calls in {args.seconds} s, decisions {result['decisions']}")
    print(f"memory: {memory}")
    print(f"audit: {audit}")
    return 0 if passed(result) else 1


def passed(result: JsonObject) -> bool:
    """Every decision was the expected one, the audit chain verifies, and memory did not
    keep growing (undecided counts as passed)."""
    memory, audit = result["memory"], result["audit"]
    if not (isinstance(memory, dict) and isinstance(audit, dict)):
        return False
    decided_right = result.get("unexpected_decisions") == 0
    return decided_right and audit.get("ok") is True and memory.get("plateaued") is not False


if __name__ == "__main__":
    sys.exit(main())
