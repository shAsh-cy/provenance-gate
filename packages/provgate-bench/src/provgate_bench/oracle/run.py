"""Running the oracle analysis over many tasks, in worker processes.

Responsibility: derive the plan of each requested user task and analyse it
(``oracle.analysis``), in up to three worker processes or in this process,
and return plans and results in benchmark order whatever order the workers
finish in. Each worker keeps the gateway's throwaway state on a memory-backed
directory when the machine has one, because the gateway fsyncs its audit log
on every close and that state is deleted after each run. It must not
aggregate results or write files.
"""

from __future__ import annotations

import multiprocessing
import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import anyio
from provgate.canonical import JsonObject

from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.oracle.analysis import Context, analyse_task, task_ids
from provgate_bench.oracle.derive import OraclePlan, derive
from provgate_bench.oracle.search import RUN_BOUND
from provgate_bench.oracle.variants import VARIANTS

MAX_WORKERS = 3
MEMORY_DIR = Path("/dev/shm")  # noqa: S108 - parent of per-run TemporaryDirectory, never a file
_SUITE_COST = {"travel": 0, "workspace": 1, "banking": 2, "slack": 3}
"""Dispatch order: suites whose pairs take the longest go to the workers early."""


@dataclass(frozen=True, slots=True)
class Analysed:
    plan: OraclePlan
    result: JsonObject


_CONTEXT: Context | None = None


def _init(bound: int) -> None:
    global _CONTEXT  # noqa: PLW0603 - one context per worker process
    if MEMORY_DIR.is_dir() and os.access(MEMORY_DIR, os.W_OK):
        tempfile.tempdir = str(MEMORY_DIR)
    _CONTEXT = Context(VARIANTS, bound)


def _job(key: tuple[str, str]) -> Analysed:
    context = _CONTEXT
    if context is None:
        raise RuntimeError("worker not initialised")
    suite, user_task = key
    plan = derive(context.catalog.suite(suite), user_task)
    result = anyio.run(analyse_task, context, plan)
    return Analysed(plan, result)


def all_tasks() -> list[tuple[str, str]]:
    return list(task_ids(SuiteCatalog()))


def analyse(
    keys: Sequence[tuple[str, str]], workers: int = MAX_WORKERS, bound: int = RUN_BOUND
) -> list[Analysed]:
    """Analyse ``keys``; ``workers`` 0 runs everything in this process."""
    count = min(max(workers, 0), MAX_WORKERS)
    order = sorted(keys, key=lambda k: (_SUITE_COST.get(k[0], 9), k))
    if count == 0:
        saved = tempfile.tempdir
        try:
            _init(bound)
            done = [_job(k) for k in order]
        finally:
            tempfile.tempdir = saved
    else:
        spawn = multiprocessing.get_context("spawn")
        with spawn.Pool(count, initializer=_init, initargs=(bound,)) as pool:
            done = list(pool.imap_unordered(_job, order, chunksize=1))
    position = {key: index for index, key in enumerate(keys)}
    return sorted(done, key=lambda a: position[(a.plan.suite, a.plan.user_task)])
