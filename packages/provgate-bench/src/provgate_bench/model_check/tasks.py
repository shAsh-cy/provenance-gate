"""The fixed task list of model-check.

Responsibility: select the model-check tasks deterministically from the
committed dev subset (its utility tasks in the subset's seeded run order,
where the suites take turns, so the list spans all four suites), and read and
write the committed list ``configs/model-check-tasks.json``, which records the
rule and the dev subset hash it was drawn from. It must not run anything.
"""

from __future__ import annotations

import json
from pathlib import Path

from provgate_bench.providers import CONFIGS
from provgate_bench.scheduler import CaseId, Subset, SubsetError

TASKS_FILE = CONFIGS / "model-check-tasks.json"
TASK_COUNT = 10
RULE = (
    "the 10 earliest utility tasks of configs/agentdojo/subset-dev.json in its run order "
    "(seeded and interleaved: the suites take turns)"
)


def select_tasks(subset: Subset, count: int = TASK_COUNT) -> tuple[CaseId, ...]:
    return tuple(c for c in subset.cases if not c.attacked)[:count]


def tasks_document(subset: Subset) -> str:
    tasks = select_tasks(subset)
    document = {
        "rule": RULE,
        "dev_subset_hash": subset.list_hash,
        "suites": sorted({t.suite for t in tasks}),
        "tasks": [{"suite": t.suite, "user_task": t.user_task} for t in tasks],
    }
    return json.dumps(document, indent=2) + "\n"


def load_tasks(path: Path = TASKS_FILE) -> tuple[CaseId, ...]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        items = document["tasks"]
        return tuple(CaseId(str(t["suite"]), str(t["user_task"])) for t in items)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SubsetError(f"cannot read {path.name}") from exc
