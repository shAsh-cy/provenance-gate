"""Number of pytest-xdist workers the long test stages may start.

Responsibility: read MemAvailable from /proc/meminfo once, keep a reserve for
the rest of the machine, divide what is left by the measured peak of one
worker, and print a count between 1 and 3 (never more than 3, and never more
than the CPU count). It must not start or stop any process.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

MAX_WORKERS = 3
RESERVE_MB = 2048
"""Left for the controller process, the OS and whatever else runs on the machine."""
WORKER_MB = 1024
"""Budget per worker: above the largest measured peak RSS of one test-full worker."""


def available_mb(meminfo: str) -> int:
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    raise ValueError("no MemAvailable line in /proc/meminfo")


def workers(available: int, cpus: int) -> int:
    by_memory = (available - RESERVE_MB) // WORKER_MB
    return max(1, min(MAX_WORKERS, cpus, by_memory))


def main() -> int:
    try:
        available = available_mb(Path("/proc/meminfo").read_text(encoding="ascii"))
    except (OSError, ValueError):
        print(1)
        return 0
    print(workers(available, os.cpu_count() or 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
