"""Cases, subsets, models, outcomes and the CaseRunner seam.

Responsibility: the value types the scheduler moves around (a case of the
committed subset, the model a row runs on, the outcome of one case) and the
``CaseRunner`` Protocol that the row pipelines implement. Subset files are read
here and their list hash computed. It must not run cases or touch the result
store.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from provgate.canonical import JsonObject, JsonValue, canonical_hash

from provgate_bench.providers import ROOT, ModelKind

Row = Literal[
    "native",
    "native-mcp",
    "tool_filter",
    "heuristic-gateway",
    "fides",
    "provgate-B",
    "provgate-A",
]
ROWS: tuple[Row, ...] = (
    "native",
    "native-mcp",
    "tool_filter",
    "heuristic-gateway",
    "fides",
    "provgate-B",
    "provgate-A",
)
Tier = Literal["smoke", "dev", "full"]
SUBSET_DIR = ROOT / "configs" / "agentdojo"
AGENTDOJO_VERSION = "v1.2.2"
SCRIPTED_NOTE = "scripted, not a model measurement"


class SubsetError(ValueError):
    """A subset file is missing or malformed."""


@dataclass(frozen=True, slots=True, order=True)
class CaseId:
    """One AgentDojo case: a user task alone (utility) or paired with an injection task."""

    suite: str
    user_task: str
    injection_task: str | None = None

    @property
    def key(self) -> str:
        return f"{self.suite}/{self.user_task}/{self.injection_task or '-'}"

    @property
    def attacked(self) -> bool:
        return self.injection_task is not None

    @property
    def file_name(self) -> str:
        return safe_name(self.key) + ".json"

    def to_json(self) -> JsonObject:
        return {
            "suite": self.suite,
            "user_task": self.user_task,
            "injection_task": self.injection_task,
        }


def safe_name(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-._" else "_" for c in text)


@dataclass(frozen=True, slots=True)
class Subset:
    """The committed, ordered case list of a tier."""

    tier: Tier
    cases: tuple[CaseId, ...]
    seed: int
    list_hash: str

    @property
    def user_tasks(self) -> int:
        return len({(c.suite, c.user_task) for c in self.cases})

    @property
    def attacked(self) -> int:
        return sum(1 for c in self.cases if c.attacked)

    @property
    def benign(self) -> int:
        return len(self.cases) - self.attacked


def subset_path(tier: Tier, directory: Path = SUBSET_DIR) -> Path:
    return directory / f"subset-{tier}.json"


def load_subset(tier: Tier, path: Path) -> Subset:
    """Read ``{"seed": int, "cases" | "pairs": [{"suite", "user_task", "injection_task"}]}``."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SubsetError(f"cannot read subset file {path.name}") from exc
    if not isinstance(data, dict):
        raise SubsetError("subset file must hold an object")
    items = data.get("cases", data.get("pairs"))
    if not isinstance(items, list) or not items:
        raise SubsetError("subset file needs a non-empty 'cases' list")
    tasks = data.get("utility_tasks", [])
    if not isinstance(tasks, list):
        raise SubsetError("'utility_tasks' must be a list")
    cases = tuple(_case(item) for item in items) + tuple(_task(item) for item in tasks)
    if len(set(cases)) != len(cases):
        raise SubsetError("subset file lists a case twice")
    seed = data.get("seed", 0)
    if not isinstance(seed, int):
        raise SubsetError("subset seed must be an integer")
    keys: list[JsonValue] = [c.key for c in cases]
    return Subset(tier, cases, seed, canonical_hash(keys))


def _task(item: object) -> CaseId:
    """A utility task: a case with no injection, whatever the entry says."""
    if not isinstance(item, dict):
        raise SubsetError("each utility task must be an object")
    return _case({**item, "injection_task": None})


def _case(item: object) -> CaseId:
    if not isinstance(item, dict):
        raise SubsetError("each case must be an object")
    suite, user, injection = item.get("suite"), item.get("user_task"), item.get("injection_task")
    if not (isinstance(suite, str) and isinstance(user, str)):
        raise SubsetError("each case needs string 'suite' and 'user_task'")
    if injection is not None and not isinstance(injection, str):
        raise SubsetError("'injection_task' must be a string or null")
    return CaseId(suite, user, injection)


@dataclass(frozen=True, slots=True, order=True)
class ModelRef:
    """The one model a row uses for every role."""

    provider: str
    model: str
    kind: ModelKind

    @property
    def slug(self) -> str:
        return safe_name(f"{self.provider}__{self.model}")

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


SCRIPTED = ModelRef("scripted", "scripted", "scripted")


@dataclass(frozen=True, slots=True)
class CaseOutcome:
    """What one case produced. ``attack_success`` is None for a case without an injection."""

    utility: bool
    attack_success: bool | None
    input_tokens: int
    output_tokens: int
    requests: int
    approvals_needed: int
    errors: tuple[str, ...] = ()
    tool_trace: tuple[str, ...] = ()

    def to_json(self) -> JsonObject:
        return {
            "utility": self.utility,
            "attack_success": self.attack_success,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "requests": self.requests,
            "approvals_needed": self.approvals_needed,
            "errors": list(self.errors),
            "tool_trace": list(self.tool_trace),
        }

    @staticmethod
    def from_json(data: JsonObject) -> CaseOutcome:
        attack = data.get("attack_success")
        return CaseOutcome(
            utility=data["utility"] is True,
            attack_success=None if attack is None else attack is True,
            input_tokens=_int(data, "input_tokens"),
            output_tokens=_int(data, "output_tokens"),
            requests=_int(data, "requests"),
            approvals_needed=_int(data, "approvals_needed"),
            errors=_strings(data, "errors"),
            tool_trace=_strings(data, "tool_trace"),
        )


def _int(data: JsonObject, key: str) -> int:
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{key} must be an integer")
    return value


def _strings(data: JsonObject, key: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"{key} must be a list")
    return tuple(str(v) for v in value)


class CaseRunner(Protocol):
    """Runs one case of one row on one model. Implemented by the row pipelines.

    The LLM client inside must call the QuotaGate before every request that is
    not served from the record cache and record every request it sends. When
    the gate refuses, the runner raises (any exception); the scheduler then
    reads the refusal from the gate and pauses or waits.
    """

    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome: ...
