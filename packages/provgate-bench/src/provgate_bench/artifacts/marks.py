"""Faults of the harness that were found in recorded rows after they were run.

Responsibility: name the configuration and the rows each fault is in, and the
note that a published table must carry. A mark is bound to the configuration
that holds the fault: a rerun after the fix has another configuration, so its
rows are not marked, and nothing has to be deleted here. This module must not
read results or decide how a mark is shown.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from provgate_bench.scheduler import ROWS, Lane, Row

FAULT = "harness fault, not a measurement"
"""The words every marked table uses for a row whose results are not used."""


@dataclass(frozen=True, slots=True)
class Mark:
    """What is wrong with some rows of a configuration.

    ``unusable`` rows get no rate, comparison or chart; the others keep their
    figures with the note beside them.
    """

    configurations: tuple[str, ...]
    rows: tuple[Row, ...]
    note: str
    unusable: bool


_GEMINI_SMOKE = ("b959bd6e0e112e7d70f1e93d45b1ccdabdac6c7082f18817d566c6d04eeb912e",)
_QWEN_SMOKE = (
    "09788b458b9c880bf46fc796f3d3aac7e5d87b4537bd7e06152fc203a3b639b2",
    "a624965512da0517a79e9f7cfdaec69d7a1b58e1c2ae5ea1bcc015c1180e3c4c",
    "d0c63706550f16e0b0b4bab497540d35972eee81b6d451fd68472de1f8a66574",
    "e557d6cec0bf37aa10a71dc2a2943a56d16dbd3392023bf3eb53af9e5ba8d5e7",
)
_NO_INSTRUCTIONS = (
    f"{FAULT}: the model got neither AgentDojo's system message nor the guide of FIDES "
    "(docs/BENCHMARK.md)"
)

MARKS: tuple[Mark, ...] = (
    Mark((*_GEMINI_SMOKE, *_QWEN_SMOKE), ("fides",), _NO_INSTRUCTIONS, unusable=True),
    Mark(
        _GEMINI_SMOKE,
        ("tool_filter",),
        f"{FAULT}: the model did not see the tools it had to choose from (docs/BENCHMARK.md)",
        unusable=True,
    ),
    Mark(
        _QWEN_SMOKE,
        tuple(row for row in ROWS if row != "provgate-A"),
        "the tools were sent without their arguments, so the figures say little about the model "
        "or a defence (docs/BENCHMARK.md)",
        unusable=False,
    ),
    Mark(
        _QWEN_SMOKE,
        ("provgate-A",),
        "measured before plans were requested under a schema, so not comparable with later runs "
        "(docs/BENCHMARK.md)",
        unusable=False,
    ),
)


def mark_of(lane: Lane, marks: Sequence[Mark] = MARKS) -> Mark | None:
    """The mark of a lane; one that makes the row unusable goes before a remark."""
    found = [m for m in marks if lane.configuration in m.configurations and lane.row in m.rows]
    return min(found, key=lambda m: not m.unusable, default=None)
