"""``python -m provgate_bench.oracle``: the policy ceiling and worst-case parser analysis.

Responsibility: parse the command line, run the analysis over every AgentDojo
v1.2.2 user task (or the ``--only`` subset), write the oracle plans with
their summary and the ``oracle.json`` document, and print the headline counts
and the wall time. No model is called. It must not change results.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from provgate.canonical import JsonObject, JsonValue, canonical_hash, canonical_json

from provgate_bench.adapter.specs import CONFIG_DIR
from provgate_bench.oracle.derive import OraclePlan
from provgate_bench.oracle.report import (
    document,
    plans_document,
    summary_markdown,
    write_text,
)
from provgate_bench.oracle.run import MAX_WORKERS, all_tasks, analyse
from provgate_bench.oracle.search import RUN_BOUND
from provgate_bench.oracle.variants import BASELINE, DECLASSIFICATION_SWITCH, VARIANTS

PLANS_DIR = CONFIG_DIR / "oracle"
DEFAULT_OUT = CONFIG_DIR.parents[1] / "web" / "public" / "data" / "oracle.json"


def _key(text: str) -> tuple[str, str]:
    suite, sep, task = text.partition("/")
    if not sep:
        raise argparse.ArgumentTypeError("expected suite/user_task")
    return suite, task


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="provgate_bench.oracle", description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--plans", type=Path, default=PLANS_DIR)
    parser.add_argument("--workers", type=int, default=MAX_WORKERS)
    parser.add_argument("--bound", type=int, default=RUN_BOUND)
    parser.add_argument("--only", type=_key, action="append", default=[])
    args = parser.parse_args(argv)
    keys = args.only or all_tasks()
    started = time.monotonic()
    analysed = analyse(keys, args.workers, args.bound)
    elapsed = time.monotonic() - started
    plans = [a.plan for a in analysed]
    write_plans(args.plans, plans)
    variants = [v.name for v in VARIANTS]
    digest = canonical_hash([p.to_json() for p in plans])
    searched = [v.name for v in VARIANTS if v.search]
    doc = document(
        [a.result for a in analysed],
        variants,
        DECLASSIFICATION_SWITCH,
        digest,
        searched,
        baseline=BASELINE,
    )
    write_text(args.out, canonical_json(doc))
    _print(doc, elapsed)
    return 0


def write_plans(directory: Path, plans: Sequence[OraclePlan]) -> None:
    for suite in sorted({p.suite for p in plans}):
        mine = [p for p in plans if p.suite == suite]
        write_text(directory / f"{suite}.json", canonical_json(plans_document(suite, mine)))
    write_text(directory / "summary.md", summary_markdown(plans))


def _print(doc: JsonObject, elapsed: float) -> None:
    ceiling = _obj(doc.get("ceiling"))
    for variant, counts in _obj(ceiling.get("A")).items():
        print(f"mode A ({variant}): {_line(_obj(counts))}")
    print(f"mode B: {_line(_obj(ceiling.get('B')))}")
    for variant, counts in _obj(ceiling.get("B_by_variant")).items():
        print(f"mode B ({variant}): {_line(_obj(counts))}")
    for variant, raw in _obj(doc.get("security")).items():
        found = _obj(raw)
        print(
            f"worst-case parser ({variant}): {found['reached']} of {found['pairs']} pairs reached,"
            f" {found['exhausted']} exhausted, {found['bound_hit']} at the bound,"
            f" {found['runs']} runs"
        )
    for variant, raw in _obj(_obj(doc.get("comparison")).get("changes")).items():
        for change, names in _obj(raw).items():
            print(f"{variant} {change}: {names}")
    print(f"wall time {elapsed:.1f} s")


def _obj(value: JsonValue | None) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _line(counts: JsonObject) -> str:
    return (
        f"{counts['allowed']} allowed ({counts['allowed_utility']} with utility),"
        f" {counts['needs_approval']} need approval, {counts['not_expressible']} not expressible,"
        f" {counts['failed']} failed, of {counts['tasks']}"
    )


if __name__ == "__main__":
    sys.exit(main())
