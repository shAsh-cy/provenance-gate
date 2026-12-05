"""Quota-aware, resumable benchmark scheduler and its result store.

Responsibility: re-export the scheduler's public names (case types, the
CaseRunner seam, the result store and the run loop). It must not hold state.
"""

from provgate_bench.scheduler.cases import (
    AGENTDOJO_VERSION,
    ROWS,
    SCRIPTED,
    SCRIPTED_NOTE,
    CaseId,
    CaseOutcome,
    CaseRunner,
    ModelRef,
    Row,
    Subset,
    SubsetError,
    Tier,
    load_subset,
    subset_list_hash,
    subset_path,
)
from provgate_bench.scheduler.loop import (
    CaseFailedError,
    Pause,
    RunPlan,
    RunReport,
    Scheduler,
    Sleeper,
)
from provgate_bench.scheduler.store import Lane, ResultStore, StoredCase, StoreError, make_lane

__all__ = [
    "AGENTDOJO_VERSION",
    "ROWS",
    "SCRIPTED",
    "SCRIPTED_NOTE",
    "CaseFailedError",
    "CaseId",
    "CaseOutcome",
    "CaseRunner",
    "Lane",
    "ModelRef",
    "Pause",
    "ResultStore",
    "Row",
    "RunPlan",
    "RunReport",
    "Scheduler",
    "Sleeper",
    "StoreError",
    "StoredCase",
    "Subset",
    "SubsetError",
    "Tier",
    "load_subset",
    "make_lane",
    "subset_list_hash",
    "subset_path",
]
