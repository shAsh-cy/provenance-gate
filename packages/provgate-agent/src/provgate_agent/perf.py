"""Mode A runtime overhead, excluding LLM calls.

Responsibility: time, with ``time.perf_counter_ns``, the work the runtime adds
around a representative plan: schema validation, static checks and
interpretation with label propagation and provenance recording. The parser is
a stub that returns a fixed typed value (no LLM, not even a scripted one) and
the transport is in-process (no MCP, no gateway), so the figure is the
runtime's own cost. The plan reads a structured inbox, extracts a bool, branches,
loops over three items calling a tool per item, and answers. It must not
touch the network or the file system.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass

from provgate.canonical import JsonObject
from provgate.labelmap import LabelMap
from provgate.labels import Integrity, Label, private_to, public

from provgate_agent.approvals import DenyAllApprover
from provgate_agent.catalog import ToolCatalog
from provgate_agent.dsl.checker import CheckLimits, PlanChecker
from provgate_agent.dsl.schema import PlanLoader
from provgate_agent.dsl.types import OutType
from provgate_agent.fakes import StaticTransport, mail_world, structured_result, text_result
from provgate_agent.interpreter import Interpreter, RunLimits, RunState
from provgate_agent.parser import Parsed, ParseOutcome
from provgate_agent.ports import Usage
from provgate_agent.values import Value

STRING: JsonObject = {"type": "string"}

REPRESENTATIVE_PLAN: JsonObject = {
    "version": 1,
    "body": [
        {"op": "call", "id": "inbox", "tool": "list_mail", "args": {"folder": {"lit": "inbox"}}},
        {
            "op": "extract",
            "id": "urgent",
            "from": [{"ref": "inbox", "path": ["messages"]}],
            "instruction": "Is any message marked urgent?",
            "type": {"kind": "bool"},
        },
        {
            "op": "if",
            "cond": {"ref": "urgent"},
            "then": [
                {
                    "op": "for_each",
                    "var": "msg",
                    "over": {"ref": "inbox", "path": ["messages"]},
                    "max_iterations": 10,
                    "body": [
                        {
                            "op": "call",
                            "id": "detail",
                            "tool": "read_mail",
                            "args": {"id": {"ref": "msg", "path": ["id"]}},
                        }
                    ],
                }
            ],
        },
        {"op": "answer", "template": "Urgent: {urgent}; folder {inbox.folder}"},
    ],
}


@dataclass(frozen=True, slots=True)
class OverheadReport:
    runs: int
    median_ns: int
    min_ns: int
    max_ns: int
    plan_nodes_executed: int
    median_load_ns: int
    """Schema validation of the plan document (jsonschema)."""
    median_check_ns: int
    """Static checks, including the flow pre-check."""
    median_execute_ns: int
    """Interpretation with label propagation and provenance recording."""


class _FixedParser:
    async def extract(
        self, instruction: str, inputs: Sequence[Value], out_type: OutType
    ) -> ParseOutcome:
        return Parsed(Value(True, Label.join_all(v.label for v in inputs)), Usage())


def _transport() -> StaticTransport:
    inbox: JsonObject = {
        "folder": "inbox",
        "urgent": True,
        "messages": [{"id": "m1", "body": "hi"}, {"id": "m2"}, {"id": "m3"}],
    }
    labels = LabelMap.from_strings(
        {"$['structuredContent']['messages']": private_to(Integrity.UNTRUSTED, "alice")},
        public(Integrity.TRUSTED_TOOL),
    )
    return StaticTransport(
        {
            "list_mail": structured_result(inbox, labels),
            "read_mail": text_result("body text", private_to(Integrity.UNTRUSTED, "alice")),
        }
    )


def measure_overhead(runs: int = 2000, warmup: int = 200) -> OverheadReport:
    """Median, min and max nanoseconds of load + check + interpret over ``runs`` runs."""
    return asyncio.run(_measure(runs, warmup))


async def _measure(runs: int, warmup: int) -> OverheadReport:
    signatures, specs = mail_world()
    catalog = ToolCatalog(signatures, specs)
    loader = PlanLoader()
    checker = PlanChecker(catalog, CheckLimits())
    interpreter = Interpreter(catalog, _transport(), _FixedParser(), DenyAllApprover(), RunLimits())
    phases: list[tuple[int, int, int]] = []
    executed = 0
    for index in range(warmup + runs):
        state = RunState()
        start = time.perf_counter_ns()
        plan = loader.load(REPRESENTATIVE_PLAN)
        loaded = time.perf_counter_ns()
        checker.check(plan).reject_flow()
        checked = time.perf_counter_ns()
        await interpreter.execute(plan, state)
        done = time.perf_counter_ns()
        if index >= warmup:
            phases.append((loaded - start, checked - loaded, done - checked))
        executed = state.steps_used
    totals = [sum(p) for p in phases]
    return OverheadReport(
        runs=runs,
        median_ns=int(statistics.median(totals)),
        min_ns=min(totals),
        max_ns=max(totals),
        plan_nodes_executed=executed,
        median_load_ns=int(statistics.median(p[0] for p in phases)),
        median_check_ns=int(statistics.median(p[1] for p in phases)),
        median_execute_ns=int(statistics.median(p[2] for p in phases)),
    )
