"""``make perf-when-quiet``: wait until the perf stage would accept this machine.

Responsibility: take the quiet guard's verdict again and again for at most
``--minutes``, print what keeps the machine busy each time, and end with
status 0 as soon as one verdict is valid, or with ``EXIT_NOT_QUIET`` and one
sentence when none was. The make target then runs the stage, or leaves it
without a stamp. It must not stop or signal another process, and must not
measure latency.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Sequence

from provgate_bench.perf.cli import EXIT_NOT_QUIET, Guard

DEFAULT_MINUTES = 30.0
INTERRUPTED = 130


def wait(
    guard: Guard,
    minutes: float,
    monotonic: Callable[[], float] = time.monotonic,
    clock: Callable[[], str] = lambda: time.strftime("%H:%M:%S"),
) -> bool:
    """Whether a verdict was valid. Each takes the guard's own sample time."""
    end = monotonic() + minutes * 60
    while True:
        verdict = guard()
        if verdict.valid:
            print(f"{clock()} quiet: the CPUs were {verdict.cpu_idle_percent}% idle", flush=True)
            return True
        print(f"{clock()} busy: {'; '.join(verdict.reasons)}", flush=True)
        if monotonic() >= end:
            return False


def main(argv: Sequence[str] | None = None, *, guard: Guard) -> int:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.perf.wait")
    parser.add_argument("--minutes", type=float, default=DEFAULT_MINUTES)
    minutes = parser.parse_args(argv).minutes
    print(f"Waiting up to {minutes:g} minutes for a quiet machine; nothing is stopped.", flush=True)
    try:
        if wait(guard, minutes):
            return 0
    except KeyboardInterrupt:
        print("\nStopped waiting; the perf stage did not run and has no stamp.")
        return INTERRUPTED
    print(
        f"The machine was never quiet in {minutes:g} minutes, so the perf stage did not run and"
        " has no stamp. End the work named above, then run `make perf-when-quiet` again."
    )
    return EXIT_NOT_QUIET


if __name__ == "__main__":
    import os
    import sys

    from provgate_bench.perf.quiet import QuietGuard, ollama_reader
    from provgate_bench.providers import OLLAMA_URL_VAR

    ollama = os.environ.get(OLLAMA_URL_VAR) or "http://127.0.0.1:11434"
    sys.exit(main(guard=QuietGuard(ps=ollama_reader(ollama)).verdict))
