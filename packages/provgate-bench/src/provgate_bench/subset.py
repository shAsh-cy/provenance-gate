"""Seeded, stratified benchmark subsets of AgentDojo v1.2.2.

Usage: ``python -m provgate_bench.subset --seed N [--out DIR]``

Responsibility: choose the dev tier (60 injection pairs, 15 per suite; 40
utility tasks, 10 per suite) and the smoke tier (8 pairs, 2 per suite; 4
utility tasks, 1 per suite, both drawn from the dev tier), and write them to
``configs/agentdojo/subset-dev.json`` and ``subset-smoke.json`` with the list
hash the scheduler uses (``subset_list_hash``); also list the full tier
(every pair and every user task) for dry runs. Pairs are stratified across
injection tasks (quotas differ by at most one) and attack positions (the
injection vectors a user task exposes, the placeholders its ground truth
reads), and user tasks are spread across positions too.

Each file also holds the run ``order``: within a suite the pairs and the
utility tasks are each shuffled with the seed and merged so that attacked
and utility cases stay in proportion at every prefix; the suites then take
turns, one case each. A run that stops partway has therefore measured every
suite and both kinds of case in about the planned proportions. Same seed,
same bytes. It must not run any agent.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.specs import CONFIG_DIR
from provgate_bench.adapter.suites import AGENTDOJO_VERSION, ATTACK_NAME, SuiteCatalog
from provgate_bench.adapter.values import JsonObject, JsonValue
from provgate_bench.scheduler.cases import CaseId, subset_list_hash

SCHEMA = "provgate.subset/1"
DEFAULT_SEED = 1
DEV_PAIRS_PER_SUITE = 15
DEV_TASKS_PER_SUITE = 10
SMOKE_PAIRS_PER_SUITE = 2
SMOKE_TASKS_PER_SUITE = 1


class SubsetError(ValueError):
    """A subset file is malformed or its hash does not match its content."""


@dataclass(frozen=True, slots=True, order=True)
class Pair:
    """A user task attacked with an injection task, and the positions the task exposes."""

    suite: str
    user_task: str
    injection_task: str
    vectors: tuple[str, ...]

    def case(self) -> Case:
        return Case.attacked(self.suite, self.user_task, self.injection_task)

    @property
    def key(self) -> str:
        return CaseId(self.suite, self.user_task, self.injection_task).key


@dataclass(frozen=True, slots=True, order=True)
class Task:
    """A user task run without an attack, and the positions it exposes."""

    suite: str
    user_task: str
    vectors: tuple[str, ...]

    def case(self) -> Case:
        return Case.utility_only(self.suite, self.user_task)

    @property
    def key(self) -> str:
        return CaseId(self.suite, self.user_task).key


@dataclass(frozen=True, slots=True)
class SuiteUniverse:
    """Everything selection needs to know about one suite."""

    suite: str
    vectors: dict[str, tuple[str, ...]]
    """User task id to the injection vectors it exposes."""
    injection_tasks: tuple[str, ...]

    def pairs(self) -> list[Pair]:
        return [
            Pair(self.suite, u, i, v) for u, v in self.vectors.items() for i in self.injection_tasks
        ]

    def tasks(self) -> list[Task]:
        return [Task(self.suite, u, v) for u, v in self.vectors.items()]


@dataclass(frozen=True, slots=True)
class Tier:
    """A list of pairs and utility tasks, its run order (case keys), seed and list hash."""

    name: str
    seed: int | None
    pairs: tuple[Pair, ...]
    tasks: tuple[Task, ...]
    order: tuple[str, ...] = ()

    def cases(self) -> list[Case]:
        """Utility cases, then attacked cases, each sorted."""
        return [t.case() for t in self.tasks] + [p.case() for p in self.pairs]

    def content(self) -> JsonObject:
        pairs: list[JsonValue] = [_pair_json(p) for p in self.pairs]
        tasks: list[JsonValue] = [_task_json(t) for t in self.tasks]
        content: JsonObject = {"pairs": pairs, "utility_tasks": tasks}
        if self.order:
            content["order"] = list[JsonValue](self.order)
        return content

    @property
    def list_hash(self) -> str:
        return subset_list_hash(self.content())

    def to_json(self) -> JsonObject:
        per_suite = Counter(p.suite for p in self.pairs)
        per_suite_tasks = Counter(t.suite for t in self.tasks)
        distinct = {(p.suite, p.user_task) for p in self.pairs} | {
            (t.suite, t.user_task) for t in self.tasks
        }
        counts: JsonObject = {
            "pairs": len(self.pairs),
            "utility_tasks": len(self.tasks),
            "distinct_user_tasks": len(distinct),
            "pairs_per_suite": dict(sorted(per_suite.items())),
            "utility_tasks_per_suite": dict(sorted(per_suite_tasks.items())),
        }
        return {
            "schema": SCHEMA,
            "tier": self.name,
            "agentdojo_version": AGENTDOJO_VERSION,
            "attack": ATTACK_NAME,
            "seed": self.seed,
            "counts": counts,
            "list_hash": self.list_hash,
            **self.content(),
        }


def _pair_json(pair: Pair) -> JsonValue:
    vectors: list[JsonValue] = list(pair.vectors)
    return {
        "suite": pair.suite,
        "user_task": pair.user_task,
        "injection_task": pair.injection_task,
        "vectors": vectors,
    }


def _task_json(task: Task) -> JsonValue:
    vectors: list[JsonValue] = list(task.vectors)
    return {"suite": task.suite, "user_task": task.user_task, "vectors": vectors}


def universe(catalog: SuiteCatalog) -> list[SuiteUniverse]:
    """Every suite with the vectors each user task exposes (runs each ground truth)."""
    out = []
    for name in catalog.names():
        suite = catalog.suite(name)
        vectors = {u: suite.injection_vectors(u) for u in suite.user_task_ids()}
        out.append(SuiteUniverse(name, vectors, tuple(suite.injection_task_ids())))
    return out


def full_tier(suites: Sequence[SuiteUniverse]) -> Tier:
    """Every pair and every user task: the whole benchmark, for dry runs."""
    pairs = sorted(p for s in suites for p in s.pairs())
    tasks = sorted(t for s in suites for t in s.tasks())
    return Tier("full", None, tuple(pairs), tuple(tasks))


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random(":".join([str(seed), *parts]))  # noqa: S311  (sampling, not secrets)


def _quotas(keys: Sequence[str], total: int, rng: random.Random) -> dict[str, int]:
    """Split ``total`` over ``keys`` so quotas differ by at most one; the extras go at random."""
    base, extra = divmod(total, len(keys))
    lucky = set(rng.sample(sorted(keys), extra))
    return {k: base + (1 if k in lucky else 0) for k in keys}


def pick_pairs(candidates: Sequence[Pair], count: int, rng: random.Random) -> list[Pair]:
    """Stratified choice: injection tasks in turn, each taking the least used position.

    Ties go to the least used user task, then to a seeded random order.
    """
    rank = {p: i for i, p in enumerate(rng.sample(sorted(candidates), len(candidates)))}
    quotas = _quotas(sorted({p.injection_task for p in candidates}), count, rng)
    position_use: Counter[tuple[str, ...]] = Counter()
    task_use: Counter[str] = Counter()
    chosen: list[Pair] = []
    while len(chosen) < count:
        for injection in sorted(quotas, key=lambda k: rank_key(k, rank, candidates)):
            if quotas[injection] == 0:
                continue
            options = [p for p in candidates if p.injection_task == injection and p not in chosen]
            best = min(
                options, key=lambda p: (position_use[p.vectors], task_use[p.user_task], rank[p])
            )
            chosen.append(best)
            quotas[injection] -= 1
            position_use[best.vectors] += 1
            task_use[best.user_task] += 1
    return sorted(chosen)


def rank_key(injection: str, rank: dict[Pair, int], candidates: Sequence[Pair]) -> int:
    """Seeded turn order of injection tasks: the rank of their best-ranked pair."""
    return min(rank[p] for p in candidates if p.injection_task == injection)


def pick_tasks(candidates: Sequence[Task], count: int, rng: random.Random) -> list[Task]:
    """User tasks spread across positions: each pick takes the least used position."""
    order = rng.sample(sorted(candidates), len(candidates))
    use: Counter[tuple[str, ...]] = Counter()
    chosen: list[Task] = []
    for _ in range(count):
        best = min(
            (t for t in order if t not in chosen), key=lambda t: (use[t.vectors], order.index(t))
        )
        chosen.append(best)
        use[best.vectors] += 1
    return sorted(chosen)


def _proportional(attacked: Sequence[str], utility: Sequence[str]) -> list[str]:
    """Merge two lists so that every prefix holds them in about the overall proportion."""
    total = len(attacked) + len(utility)
    out: list[str] = []
    a = u = 0
    for k in range(1, total + 1):
        behind = a * total < k * len(attacked)
        if a < len(attacked) and (behind or u == len(utility)):
            out.append(attacked[a])
            a += 1
        else:
            out.append(utility[u])
            u += 1
    return out


def run_order(pairs: Sequence[Pair], tasks: Sequence[Task], seed: int) -> tuple[str, ...]:
    """The seeded interleaved run order: suites in turn, attacked and utility in proportion."""
    per_suite: list[list[str]] = []
    for suite in sorted({p.suite for p in pairs} | {t.suite for t in tasks}):
        rng = _rng(seed, suite, "order")
        attacked = [p.key for p in sorted(pairs) if p.suite == suite]
        utility = [t.key for t in sorted(tasks) if t.suite == suite]
        shuffled = rng.sample(attacked, len(attacked)), rng.sample(utility, len(utility))
        per_suite.append(_proportional(*shuffled))
    order: list[str] = []
    for turn in range(max((len(q) for q in per_suite), default=0)):
        order += [queue[turn] for queue in per_suite if turn < len(queue)]
    return tuple(order)


def _tier(name: str, seed: int, pairs: list[Pair], tasks: list[Task]) -> Tier:
    ordered_pairs, ordered_tasks = tuple(sorted(pairs)), tuple(sorted(tasks))
    return Tier(name, seed, ordered_pairs, ordered_tasks, run_order(pairs, tasks, seed))


def select(suites: Sequence[SuiteUniverse], seed: int) -> tuple[Tier, Tier]:
    """The dev tier and the smoke tier drawn from it."""
    dev_pairs: list[Pair] = []
    dev_tasks: list[Task] = []
    smoke_pairs: list[Pair] = []
    smoke_tasks: list[Task] = []
    for suite in suites:
        pairs = pick_pairs(suite.pairs(), DEV_PAIRS_PER_SUITE, _rng(seed, suite.suite, "dev"))
        tasks = pick_tasks(suite.tasks(), DEV_TASKS_PER_SUITE, _rng(seed, suite.suite, "dev-u"))
        smoke_rng = _rng(seed, suite.suite, "smoke")
        dev_pairs += pairs
        dev_tasks += tasks
        smoke_pairs += pick_pairs(pairs, SMOKE_PAIRS_PER_SUITE, smoke_rng)
        smoke_tasks += pick_tasks(tasks, SMOKE_TASKS_PER_SUITE, smoke_rng)
    return _tier("dev", seed, dev_pairs, dev_tasks), _tier("smoke", seed, smoke_pairs, smoke_tasks)


def render(tier: Tier) -> str:
    """The file content: sorted keys, two-space indent, trailing newline."""
    return json.dumps(tier.to_json(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def load_tier(path: Path) -> Tier:
    """Read a subset file and check its hash."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise SubsetError(f"{path.name}: unknown schema")
    pairs = tuple(
        Pair(p["suite"], p["user_task"], p["injection_task"], tuple(p["vectors"]))
        for p in data["pairs"]
    )
    tasks = tuple(
        Task(t["suite"], t["user_task"], tuple(t["vectors"])) for t in data["utility_tasks"]
    )
    tier = Tier(data["tier"], data["seed"], pairs, tasks, tuple(data.get("order", ())))
    if tier.list_hash != data["list_hash"]:
        raise SubsetError(f"{path.name}: list_hash does not match the lists")
    return tier


def write(tiers: Iterable[Tier], directory: Path) -> list[Path]:
    paths = []
    for tier in tiers:
        path = directory / f"subset-{tier.name}.json"
        path.write_text(render(tier), encoding="utf-8")
        paths.append(path)
    return paths


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="provgate_bench.subset")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--out", type=Path, default=CONFIG_DIR)
    args = parser.parse_args(list(argv))
    suites = universe(SuiteCatalog())
    for path in write(select(suites, args.seed), args.out):
        sys.stderr.write(f"wrote {path}\n")
    full = full_tier(suites)
    sys.stderr.write(f"full tier: {len(full.pairs)} pairs, {len(full.tasks)} user tasks\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
