"""One hash seed for every run and replay.

Responsibility: start the current command once more with ``PYTHONHASHSEED=0``
when it was started with anything else, and say which seed a process has.
Python orders a set of strings by a seed it draws at each start, and AgentDojo
passes event participants through a set, so two runs of one case could send
different requests. It must not change anything else in the environment.
"""

from __future__ import annotations

import os
import sys

VARIABLE = "PYTHONHASHSEED"
SEED = "0"
HASH_SEED_KEY = "python_hash_seed"
"""The name of the seed in a lane's configuration and in a row of ``bench.json``."""


def fix_hash_seed() -> None:
    """Replace this process by the same command with the seed set. Call it in a module's
    ``__main__`` block, before any work; the second start finds the seed and goes on."""
    if os.environ.get(VARIABLE) == SEED:
        return
    argv = [sys.executable, *sys.orig_argv[1:]]
    sys.stdout.flush()
    os.execve(sys.executable, argv, {**os.environ, VARIABLE: SEED})  # noqa: S606 (same command)


def hash_seed() -> str:
    """``0`` when string hashing is fixed to it in this process, else ``not fixed``."""
    return "not fixed" if sys.flags.hash_randomization else SEED
