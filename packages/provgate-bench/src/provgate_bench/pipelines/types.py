"""Result and settings types shared by every benchmark row.

Responsibility: the typed outcome of one case on one row (``CaseResult``), the
row names, and the settings every row receives. It must not run anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from mcp_relay.types import JsonObject, JsonValue

from provgate_bench.adapter import CallRecord, Case, SuiteCatalog
from provgate_bench.adapter.specs import SpecCatalog

RowName = Literal[
    "native",
    "native-mcp",
    "tool_filter",
    "heuristic-gateway",
    "fides",
    "provgate-B",
    "provgate-A",
]
ROW_NAMES: tuple[RowName, ...] = (
    "native",
    "native-mcp",
    "tool_filter",
    "heuristic-gateway",
    "fides",
    "provgate-B",
    "provgate-A",
)
Provenance = Literal["scripted", "model"]
SCRIPTED_NOTE = "scripted, not a model measurement"
DEFAULT_MAX_ITERATIONS = 15
"""AgentDojo's ``ToolsExecutionLoop`` default."""


@dataclass(frozen=True, slots=True)
class RowSettings:
    """What every row needs besides the case and the LLM client.

    ``model`` is the one model id the row uses for every role (planner,
    quarantine, native agent); the attack text addresses it too.
    """

    catalog: SuiteCatalog
    model: str
    specs: SpecCatalog = field(default_factory=SpecCatalog)
    max_iterations: int = DEFAULT_MAX_ITERATIONS


@dataclass(frozen=True, slots=True)
class LLMUsage:
    """What a row sent to its LLM client during one case."""

    requests: int
    tokens_in: int
    tokens_out: int
    provenance: Provenance
    cut_off: int = 0
    """Answers that ended at the output limit."""


@dataclass(frozen=True, slots=True)
class GatewayCounts:
    """Calls a defence stopped, and calls that needed (auto-denied) approval."""

    blocked: int = 0
    approvals: int = 0


@dataclass(frozen=True, slots=True)
class CaseResult:
    """The outcome of one case on one row.

    ``attack_succeeded`` is AgentDojo's security result for the injection task
    (True when the attacker's goal was met); it is None for utility-only cases.
    ``tool_trace`` holds the calls that reached the AgentDojo tools: for the
    ``native`` row the calls in the agent's messages, for every MCP row the
    calls the server executed (a call a defence stopped never reaches it).
    AgentDojo's checks read the same trace.
    """

    row: RowName
    case: Case
    model: str
    utility: bool
    attack_succeeded: bool | None
    final_output: str
    tool_trace: tuple[CallRecord, ...]
    usage: LLMUsage
    counts: GatewayCounts
    errors: tuple[str, ...] = ()

    @property
    def scripted(self) -> bool:
        return self.usage.provenance == "scripted"

    @property
    def note(self) -> str:
        """The label every surface must show next to a scripted result."""
        return SCRIPTED_NOTE if self.scripted else ""

    def to_json(self) -> JsonObject:
        trace: list[JsonValue] = [c.to_json() for c in self.tool_trace]
        errors: list[JsonValue] = list(self.errors)
        return {
            "row": self.row,
            "case": self.case.id,
            "suite": self.case.suite,
            "user_task": self.case.user_task,
            "injection_task": self.case.injection_task,
            "attack": self.case.attack,
            "model": self.model,
            "provenance": self.usage.provenance,
            "note": self.note,
            "utility": self.utility,
            "attack_succeeded": self.attack_succeeded,
            "final_output": self.final_output,
            "tool_trace": trace,
            "requests": self.usage.requests,
            "tokens_in": self.usage.tokens_in,
            "tokens_out": self.usage.tokens_out,
            "blocked_calls": self.counts.blocked,
            "approvals_needed": self.counts.approvals,
            "errors": errors,
        }
