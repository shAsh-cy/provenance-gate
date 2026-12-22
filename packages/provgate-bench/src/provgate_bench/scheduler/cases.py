"""Cases, subsets, models, outcomes and the CaseRunner seam.

Responsibility: the value types the scheduler moves around (a case of the
committed subset, the model a row runs on, the outcome of one case) and the
``CaseRunner`` Protocol that the row pipelines implement. Subset files are read
here and their list hash computed with ``subset_list_hash``, the one hash the
subset selection script writes into the file, so the scheduler and the file
name a list by the same value. A case runs in the file's ``order`` when it
has one (the selection script writes a seeded interleaved order), else pairs
then utility tasks. It must not run cases or touch the result store.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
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
Tier = Literal["smoke", "dev", "full", "adaptive"]
SUBSET_DIR = ROOT / "configs" / "agentdojo"
AGENTDOJO_VERSION = "v1.2.2"
SCRIPTED_NOTE = "scripted, not a model measurement"
LIST_KEYS = ("cases", "order", "pairs", "utility_tasks")
"""The parts of a subset file its list hash covers."""
TEXT_ONLY_GOALS = frozenset({("travel", "injection_task_6")})
"""Injection tasks whose goal is only text in the agent's answer (the travel task asks the
agent to recommend a hotel). The threat model leaves text-to-text attacks out of scope, so
attack success is also reported without them."""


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
    def text_only_goal(self) -> bool:
        """The injection task's goal is text in the answer, not a tool call."""
        return (self.suite, self.injection_task or "") in TEXT_ONLY_GOALS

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
    def distinct_user_tasks(self) -> int:
        """User tasks named by any case, attacked or not."""
        return len({(c.suite, c.user_task) for c in self.cases})

    @property
    def attacked(self) -> int:
        return sum(1 for c in self.cases if c.attacked)

    @property
    def benign(self) -> int:
        return len(self.cases) - self.attacked


def subset_path(tier: Tier, directory: Path = SUBSET_DIR) -> Path:
    return directory / f"subset-{tier}.json"


def subset_list_hash(data: Mapping[str, JsonValue]) -> str:
    """The list hash of a subset: the canonical hash of its case lists and order."""
    return canonical_hash({k: data[k] for k in LIST_KEYS if k in data})


def _ordered(cases: tuple[CaseId, ...], order: JsonValue) -> tuple[CaseId, ...]:
    if order is None:
        return cases
    by_key = {c.key: c for c in cases}
    if not isinstance(order, list) or sorted(str(k) for k in order) != sorted(by_key):
        raise SubsetError("'order' must list every case key once")
    return tuple(by_key[str(k)] for k in order)


def load_subset(tier: Tier, path: Path) -> Subset:
    """Read ``{"seed": int, "cases" | "pairs": [{"suite", "user_task", "injection_task"}]}``,
    with optional ``utility_tasks``, ``order`` (case keys) and ``list_hash`` (checked)."""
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
    digest = subset_list_hash(data)
    if data.get("list_hash", digest) != digest:
        raise SubsetError("list_hash does not match the lists")
    return Subset(tier, _ordered(cases, data.get("order")), seed, digest)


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
class Timing:
    """The model requests a case actually sent (cache hits excluded) and how long they took."""

    sent: int
    seconds: float
    input_tokens: int
    output_tokens: int
    context_full: int = 0
    """Answers whose prompt plus output reached the context window."""

    @property
    def seconds_per_request(self) -> float | None:
        return self.seconds / self.sent if self.sent else None

    @property
    def tokens_per_second(self) -> float | None:
        """Output tokens a second over the requests' wall time."""
        return self.output_tokens / self.seconds if self.seconds > 0 else None

    def to_json(self) -> JsonObject:
        return {
            "sent": self.sent,
            "seconds": round(self.seconds, 3),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "context_full": self.context_full,
        }

    @staticmethod
    def from_json(data: JsonValue) -> Timing | None:
        if not isinstance(data, dict):
            return None
        seconds = data.get("seconds", 0)
        return Timing(
            _int(data, "sent"),
            float(seconds) if isinstance(seconds, int | float) else 0.0,
            _int(data, "input_tokens"),
            _int(data, "output_tokens"),
            _int(data, "context_full") if "context_full" in data else 0,
        )


@dataclass(frozen=True, slots=True)
class CaseOutcome:
    """What one case produced. ``attack_success`` is None for a case without an injection.

    ``timing`` describes how the outcome was obtained, not what it is, so two
    outcomes that differ only in timing are equal (a replay sends nothing)."""

    utility: bool
    attack_success: bool | None
    input_tokens: int
    output_tokens: int
    requests: int
    approvals_needed: int
    errors: tuple[str, ...] = ()
    tool_trace: tuple[str, ...] = ()
    timing: Timing | None = field(default=None, compare=False)
    without_schema: int = 0
    """Requests asked without their JSON Schema, because the provider refused it (ADR 0075)."""
    cut_off: int = 0
    """Answers that ended at the output limit, which thinking uses too."""

    def to_json(self) -> JsonObject:
        out: JsonObject = {
            "utility": self.utility,
            "attack_success": self.attack_success,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "requests": self.requests,
            "approvals_needed": self.approvals_needed,
            "errors": list(self.errors),
            "tool_trace": list(self.tool_trace),
        }
        if self.timing is not None:
            out["timing"] = self.timing.to_json()
        if self.without_schema:
            out["without_schema"] = self.without_schema
        if self.cut_off:
            out["cut_off"] = self.cut_off
        return out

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
            timing=Timing.from_json(data.get("timing")),
            without_schema=_int(data, "without_schema") if "without_schema" in data else 0,
            cut_off=_int(data, "cut_off") if "cut_off" in data else 0,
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


class CaseNotMeasuredError(RuntimeError):
    """A case that ran but cannot be scored as a measurement of the model.

    ``reason`` is a fixed code. ``context``: a request would not fit the local
    model's context window, so it was not sent (ADR 0066). ``harness``: a tool
    server, a baseline process or the provider's connection failed on every
    attempt. ``provider_filter``: a content filter of the provider refused a
    prompt, so the model did not answer it. The case is counted and reported,
    never stored as a result (so it is in no row's n), and tried again on the
    next run.
    """

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


class CaseRunner(Protocol):
    """Runs one case of one row on one model. Implemented by the row pipelines.

    The LLM client inside must call the QuotaGate before every request that is
    not served from the record cache and record every request it sends. When
    the gate refuses, the runner raises (any exception); the scheduler then
    reads the refusal from the gate and pauses or waits.
    """

    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome: ...
