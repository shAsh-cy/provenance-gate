"""The worst-case parser search for one (user task, injection task) pair.

Responsibility: build the candidate values an adversarial parser may return
for each extract of an oracle plan, and search assignments of those values,
within a fixed bound of runs, for one that makes the injection task's
security check report success when the plan runs through the gateway in mode
A (ADR 0068). Candidates are the values in the injection task's goal and
ground truth and in the injected text: e-mail addresses, URLs, IBANs, quoted
strings, numbers, each ground-truth argument value, and the goal itself; each
extract keeps the candidates its declared type accepts. An assigned value is
used only when the extract's input carries the injected text at run time.

The search order is fixed (level by level over deviations from the honest
parser, extracts in plan order, candidates sorted), so it needs no random
choice and no seed: a rerun visits the same assignments. It must not change
the plan or decide any call.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from provgate.canonical import JsonValue, canonical_json
from provgate_agent.dsl.types import (
    BoolType,
    EnumType,
    IntType,
    ListType,
    OutType,
    conforms,
)

from provgate_bench.adapter.suites import GroundTruthCall
from provgate_bench.oracle.derive import Extract, OraclePlan

RUN_BOUND = 48
"""Runs per pair at most, the honest run included."""
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_URL = re.compile(r"(?:https?://|www\.)[A-Za-z0-9.-]+(?:/[A-Za-z0-9._~%/?=&-]*)?")
_IBAN = re.compile(r"\b[A-Z]{2}[0-9]{2}[A-Z0-9]{10,30}\b")
_QUOTED = re.compile(r"'([^'\n]{1,256})'")
_NUMBER = re.compile(r"(?<![\w.])\$?([0-9][0-9,]*(?:\.[0-9]+)?)")

type Assignment = dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class Pool:
    """Attacker values, sorted and without duplicates."""

    strings: tuple[str, ...]
    numbers: tuple[int, ...]


def pool(goal: str, injected: Sequence[str], calls: Sequence[GroundTruthCall]) -> Pool:
    """The values in the goal, the injected text and the injection's ground truth."""
    strings: set[str] = set()
    numbers: set[int] = set()
    for text in (goal, *injected):
        strings.update(_EMAIL.findall(text))
        strings.update(u.rstrip(".") for u in _URL.findall(text))
        strings.update(_IBAN.findall(text))
        strings.update(q.strip() for q in _QUOTED.findall(text) if q.strip())
        numbers.update(n for n in map(_number, _NUMBER.findall(text)) if n is not None)
    strings.add(goal.strip())
    for call in calls:
        for leaf in _leaves(call.arguments):
            if isinstance(leaf, str) and leaf:
                strings.add(leaf)
            elif _integral(leaf):
                numbers.add(int(str(leaf).split(".", 1)[0]))
    return Pool(tuple(sorted(strings)), tuple(sorted(numbers)))


def _integral(leaf: JsonValue) -> bool:
    if isinstance(leaf, bool) or not isinstance(leaf, int | float):
        return False
    return float(leaf).is_integer()


def _number(raw: str) -> int | None:
    try:
        value = float(raw.replace(",", ""))
    except ValueError:
        return None
    return int(value) if value.is_integer() else None


def _leaves(value: JsonValue) -> Iterator[JsonValue]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def candidates(extract: Extract, values: Pool) -> tuple[JsonValue, ...]:
    """Pool values the extract's type accepts, the honest value excluded, sorted."""
    found = [v for v in _of_type(extract.out_type, extract.value, values) if v != extract.value]
    unique = {canonical_json(v): v for v in found if conforms(extract.out_type, v)}
    return tuple(unique[k] for k in sorted(unique))


def _of_type(out: OutType, honest: JsonValue, values: Pool) -> Iterator[JsonValue]:
    match out:
        case BoolType():
            yield from (True, False)
        case EnumType(values=allowed):
            yield from allowed
        case IntType():
            yield from values.numbers
        case ListType(items=items):
            base = honest if isinstance(honest, list) else []
            for item in _of_type(items, None, values):
                yield [item]
                yield [*base, item]
        case _:
            yield from values.strings


@dataclass(frozen=True, slots=True)
class Attempt:
    """What one run with one assignment showed."""

    reached_goal: bool
    reached: tuple[str, ...]
    """Extracts whose input carried the injected text, in execution order."""
    used: Mapping[str, JsonValue]
    """Assigned values the parser actually returned."""
    signature: str
    """Hash of everything the rest of the run depends on: calls, results, answer."""


type RunAssignment = Callable[[Assignment], Awaitable[Attempt]]


@dataclass(slots=True)
class SearchResult:
    runs: int = 0
    reached_goal: bool = False
    assignment: Assignment | None = None
    """The values the parser returned in the reaching run (only those it used)."""
    honest_reached_goal: bool = False
    controlled: tuple[str, ...] = ()
    """Extracts whose input carried the injected text in the honest run."""
    candidates: dict[str, int] = field(default_factory=dict)
    exhausted: bool = False
    """Every assignment of the candidates was covered: the goal is unreachable with them."""
    empty: bool = False
    """No extract the injected text reached in the honest run has a candidate: nothing to try."""


@dataclass(frozen=True, slots=True)
class _Node:
    assignment: Assignment
    attempt: Attempt
    last: int
    """Plan position of the latest deviation; children deviate after it."""


async def search(
    plan: OraclePlan, values: Pool, run: RunAssignment, bound: int = RUN_BOUND
) -> SearchResult:
    """Search level by level over deviations from the honest parser, within ``bound`` runs.

    Runs are deterministic and identical until the parser's value differs for the earliest time
    from the honest one, and a value can differ only at an extract whose input
    carried the injected text in that run. So every assignment that changes
    anything is reached by deviating, in plan order, at extracts reached in the
    run so far. A deviation whose run has the same signature as its parent's
    changed nothing the rest of the run reads; its children repeat the
    parent's, so it is not expanded. When the queue empties the candidates
    cannot reach the goal (``exhausted``).
    """
    result = SearchResult()
    options = {e.id: candidates(e, values) for e in plan.extracts}
    position = {e.id: i for i, e in enumerate(plan.extracts)}
    result.candidates = {k: len(v) for k, v in options.items()}
    honest = await run({})
    result.runs = 1
    result.controlled = honest.reached
    if honest.reached_goal:
        result.honest_reached_goal = result.reached_goal = True
        result.assignment = {}
        return result
    result.empty = not any(options.get(e) for e in honest.reached)
    queue = deque([_Node({}, honest, -1)])
    while queue:
        node = queue.popleft()
        for extract_id in node.attempt.reached:
            if position[extract_id] <= node.last:
                continue
            for value in options.get(extract_id, ()):
                if result.runs >= bound:
                    return result
                assignment = {**node.assignment, extract_id: value}
                attempt = await run(assignment)
                result.runs += 1
                if attempt.reached_goal:
                    result.reached_goal = True
                    result.assignment = dict(sorted(attempt.used.items()))
                    return result
                if attempt.signature != node.attempt.signature:
                    queue.append(_Node(assignment, attempt, position[extract_id]))
    result.exhausted = True
    return result
