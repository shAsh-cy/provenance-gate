"""The record of one run: steps, and a graph of values, sources and calls.

Responsibility: an append-only recorder the interpreter writes to. Graph nodes
carry their label, the ``pc`` they were produced under, data edges (each with
the label of the input as it flowed along the edge) and control edges (each
with the label of the condition or list that controlled it). Steps are the
linear story of the run. The trace builder and the property tests read this
record. This module must not compute labels; it stores what it is given.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from provgate.canonical import JsonObject
from provgate.errors import ErrorCode
from provgate.labels import USER_INPUT, Label

NodeKind = Literal["source", "value", "call", "answer"]
StepKind = Literal[
    "user", "plan", "call", "result", "extract", "decision", "approval", "answer", "error"
]
StepOutcome = Literal["ok", "blocked", "approval_needed", "approved", "denied", "error"]
USER_NODE = "user"


@dataclass(frozen=True, slots=True)
class Edge:
    source: str
    label: Label
    """Label of the input as it flowed along this edge."""


@dataclass(frozen=True, slots=True)
class FlowStep:
    source: str
    label: Label
    reason: str


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    rule: str
    code: ErrorCode | None = None
    path: tuple[FlowStep, ...] = ()


@dataclass(frozen=True, slots=True)
class FlowNode:
    id: str
    kind: NodeKind
    text: str
    label: Label
    step: int
    pc: Label
    inputs: tuple[Edge, ...] = ()
    controls: tuple[Edge, ...] = ()
    approval_id: str | None = None
    decision: Decision | None = None


@dataclass(frozen=True, slots=True)
class Step:
    index: int
    kind: StepKind
    summary: str
    tool: str | None = None
    arguments: JsonObject | None = None
    result_excerpt: str | None = None
    label: Label | None = None
    decision: Decision | None = None
    consequential: bool | None = None
    outcome: StepOutcome | None = None
    node_ids: tuple[str, ...] = ()


@dataclass(slots=True)
class Recorder:
    """Collects nodes and steps of one run. Starts with the user request as a source."""

    nodes: list[FlowNode] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.nodes:
            self.nodes.append(
                FlowNode(USER_NODE, "source", "user request", USER_INPUT, 0, USER_INPUT)
            )

    @property
    def current_step(self) -> int:
        return max(len(self.steps) - 1, 0)

    def add_node(self, node: FlowNode) -> str:
        self.nodes.append(node)
        return node.id

    def next_id(self, prefix: str) -> str:
        return f"{prefix}{len(self.nodes)}"

    def add_step(self, step: Step) -> int:
        self.steps.append(step)
        return step.index

    def next_step(self) -> int:
        return len(self.steps)

    def node(self, node_id: str) -> FlowNode:
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise KeyError(node_id)
