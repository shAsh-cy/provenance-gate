"""The plan interpreter: executes a checked plan while propagating labels.

Responsibility: run a plan node by node against a :class:`ToolTransport`, keep
every value labelled, keep the program-counter label ``pc`` (entering an ``if``
joins ``pc`` with the condition's label; a ``for_each`` joins it with the list's
label; every value produced and every call made under it is joined with it),
check each consequential call against P-T and P-F before sending it, route
violations and gateway denials to the injected :class:`Approver`, enforce a
hard cap on executed steps, and record a provenance graph. A call is always
sent with its own labels and ``pc``, plus the approval id when approved.
Integrity rises only through an approval that the gateway reports it consumed
for that call (``Label.endorsed``), which creates new values that carry the
approval id.

It must not: show anything to the planner (errors carry a fixed code and a
node path only), combine labels other than with ``Label.join``, or retry a
denied call without an approval, or report where inside a branch or loop
whose ``pc`` is above BOTTOM a fault happened (see :func:`_concealed`).

Known limitations (not prevented here): text-to-text attacks, where untrusted
content misleads the final answer or chooses among values the policy already
permits; and plans fixed before reading data over-defend on tasks that need
dynamic planning (AgentDyn, arXiv 2602.03117, finds 6 of AgentDojo's 97 tasks
need it).
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field, replace
from typing import Literal

from provgate.canonical import JsonObject, JsonValue
from provgate.errors import ErrorCode
from provgate.jsonpath import Path
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, USER_INPUT, Label

from provgate_agent.approvals import ApprovalRequest, Approver
from provgate_agent.catalog import CONTENT, STRUCTURED, ToolCatalog, ToolEntry
from provgate_agent.dsl.ast import (
    AnswerNode,
    CallNode,
    ExtractNode,
    ForEachNode,
    IfNode,
    LetNode,
    Lit,
    Node,
    Plan,
    Ref,
    Where,
)
from provgate_agent.errors import ConcealedFaultError, ExecutionError, pointer
from provgate_agent.outcomes import Completed, Denied, classify
from provgate_agent.parser import ExtractParser, NotEnoughInformation
from provgate_agent.policy import (
    CallLabels,
    Endorse,
    Violation,
    recipients_of,
    user_endorsed,
    violations,
)
from provgate_agent.ports import LabeledResult, ToolTransport, Usage
from provgate_agent.provenance import (
    USER_NODE,
    Decision,
    Edge,
    FlowNode,
    FlowStep,
    Recorder,
    Step,
    StepOutcome,
)
from provgate_agent.values import Slot, Value, excerpt, render

EXCERPT = 2000
GATEWAY_RULE = "gateway"
NODE_TEXT = 120
CallStatus = Literal["ok", "blocked", "error"]


@dataclass(frozen=True, slots=True)
class RunLimits:
    max_steps: int = 2000
    """Hard cap on executed nodes, loop iterations included, per plan execution."""


@dataclass(frozen=True, slots=True)
class CallRecord:
    tool: str
    arguments: JsonObject
    arg_labels: tuple[tuple[str, Label], ...]
    pc: Label
    approval_id: str | None
    status: CallStatus
    consequential: bool
    node_path: str


@dataclass(slots=True)
class RunState:
    """Mutable state of one user request, shared by every plan attempt."""

    recorder: Recorder = field(default_factory=Recorder)
    calls: list[CallRecord] = field(default_factory=list)
    approvals_needed: int = 0
    blocked_calls: int = 0
    parser_usage: Usage = field(default_factory=Usage)
    answer: Value | None = None
    steps_used: int = 0

    def add_parser_usage(self, usage: Usage) -> None:
        self.parser_usage = Usage(
            self.parser_usage.input_tokens + usage.input_tokens,
            self.parser_usage.output_tokens + usage.output_tokens,
        )


class CallBlockedError(Exception):
    """A call was denied and not approved. The run stops; it is not re-planned."""

    def __init__(self, code: ErrorCode, node_path: str) -> None:
        super().__init__(f"{code.value} at {node_path}")
        self.code = code
        self.node_path = node_path


@dataclass(frozen=True, slots=True)
class Ctx:
    """Control context: ``pc`` and the control edges that raised it."""

    pc: Label
    controls: tuple[Edge, ...]


type Scope = dict[str, Slot]


@dataclass(frozen=True, slots=True)
class _Prepared:
    """A call ready to send: data, labels, and the graph edges of its inputs."""

    entry: ToolEntry
    node: CallNode
    arguments: JsonObject
    labels: dict[str, Label]
    pc: Label
    edges: dict[str, Edge]
    approval_id: str | None = None

    @property
    def inputs(self) -> tuple[Edge, ...]:
        return tuple(self.edges[name] for name in sorted(self.edges))


class Interpreter:
    def __init__(  # noqa: PLR0917 - the documented public constructor
        self,
        catalog: ToolCatalog,
        transport: ToolTransport,
        parser: ExtractParser,
        approver: Approver,
        limits: RunLimits,
        endorse: Endorse = user_endorsed,
    ) -> None:
        """``endorse`` picks the recipients P-F treats as named by the user (ADR 0063)."""
        self._endorsed = endorse
        self._catalog = catalog
        self._transport = transport
        self._parser = parser
        self._approver = approver
        self._limits = limits

    async def execute(self, plan: Plan, state: RunState) -> None:
        """Run ``plan``. Raises ExecutionError or CallBlockedError."""
        state.answer = None
        state.steps_used = 0
        await self._block(state, plan.body, {}, Ctx(BOTTOM, ()))

    async def _block(
        self, state: RunState, nodes: tuple[Node, ...], outer: Scope, ctx: Ctx
    ) -> None:
        scope = dict(outer)
        for node in nodes:
            self._tick(state, node.where)
            await self._node(state, node, scope, ctx)

    def _tick(self, state: RunState, where: Where) -> None:
        state.steps_used += 1
        if state.steps_used > self._limits.max_steps:
            raise ExecutionError(ErrorCode.PLAN_LOOP_BOUND, pointer(*where))

    async def _node(self, state: RunState, node: Node, scope: Scope, ctx: Ctx) -> None:
        match node:
            case CallNode():
                await self._call(state, node, scope, ctx)
            case ExtractNode():
                await self._extract(state, node, scope, ctx)
            case LetNode():
                self._let(state, node, scope, ctx)
            case IfNode():
                await self._if(state, node, scope, ctx)
            case ForEachNode():
                await self._for_each(state, node, scope, ctx)
            case AnswerNode():
                self._answer(state, node, scope, ctx)

    # ---- values ------------------------------------------------------------

    def _slot(self, scope: Scope, ref: Ref, where: Where) -> Slot:
        slot = scope.get(ref.name)
        if slot is None:
            raise ExecutionError(ErrorCode.PLAN_UNDEFINED_VARIABLE, pointer(*where))
        return slot

    def _eval(self, scope: Scope, expr: Ref | Lit, ctx: Ctx, where: Where) -> tuple[Value, Edge]:
        """The value of an expression under ``pc``, and the data edge it came along."""
        if isinstance(expr, Lit):
            return Value(expr.value, USER_INPUT.join(ctx.pc)), Edge(USER_NODE, USER_INPUT)
        slot = self._slot(scope, expr, where)
        try:
            value = slot.select(expr.path)
        except (KeyError, IndexError, TypeError):
            raise ExecutionError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where)) from None
        return value.raised(ctx.pc), Edge(slot.node, value.label)

    def _value_node(
        self, state: RunState, name: str, value: Value, ctx: Ctx, inputs: tuple[Edge, ...]
    ) -> str:
        recorder = state.recorder
        node_id = recorder.next_id("v")
        text = f"{name} = {excerpt(value.data, NODE_TEXT)}"
        recorder.add_node(
            FlowNode(
                node_id,
                "value",
                text,
                value.label,
                recorder.current_step,
                ctx.pc,
                inputs,
                ctx.controls,
            )
        )
        return node_id

    def _let(self, state: RunState, node: LetNode, scope: Scope, ctx: Ctx) -> None:
        where = (*node.where, "value")
        value, edge = self._eval(scope, node.value, ctx, where)
        node_id = self._value_node(state, node.id, value, ctx, (edge,))
        if isinstance(node.value, Lit):
            scope[node.id] = Slot.of(value, node_id)
            return
        source = self._slot(scope, node.value, where)
        scope[node.id] = source.view(node.value.path, ctx.pc, node_id)

    async def _extract(self, state: RunState, node: ExtractNode, scope: Scope, ctx: Ctx) -> None:
        pairs = [
            self._eval(scope, ref, ctx, (*node.where, "from", i))
            for i, ref in enumerate(node.sources)
        ]
        values = [v for v, _ in pairs]
        outcome = await self._parser.extract(node.instruction, values, node.out_type)
        state.add_parser_usage(outcome.usage)
        if isinstance(outcome, NotEnoughInformation):
            self._step(
                state,
                Step(state.recorder.next_step(), "extract", "no valid value", outcome="error"),
            )
            raise ExecutionError(ErrorCode.PARSER_NOT_ENOUGH_INFORMATION, pointer(*node.where))
        value = outcome.value.raised(ctx.pc)
        index = self._step(
            state,
            Step(state.recorder.next_step(), "extract", f"extract {node.id}", label=value.label),
        )
        node_id = self._value_node(state, node.id, value, ctx, tuple(e for _, e in pairs))
        self._attach(state, index, node_id)
        scope[node.id] = Slot.of(value, node_id)

    def _answer(self, state: RunState, node: AnswerNode, scope: Scope, ctx: Ctx) -> None:
        texts: list[str] = []
        label = ctx.pc
        inputs: list[Edge] = []
        for part in node.parts:
            if isinstance(part, str):
                texts.append(part)
                continue
            value, edge = self._eval(scope, part.ref, ctx, (*node.where, "template"))
            texts.append(render(value.data))
            label = label.join(value.label)
            inputs.append(edge)
        state.answer = Value("".join(texts), label)
        index = self._step(state, Step(state.recorder.next_step(), "answer", "answer", label=label))
        recorder = state.recorder
        node_id = recorder.next_id("a")
        recorder.add_node(
            FlowNode(node_id, "answer", "answer", label, index, ctx.pc, tuple(inputs), ctx.controls)
        )
        self._attach(state, index, node_id)

    # ---- control -----------------------------------------------------------

    async def _if(self, state: RunState, node: IfNode, scope: Scope, ctx: Ctx) -> None:
        where = (*node.where, "cond")
        cond, edge = self._eval(scope, node.cond, ctx, where)
        inner = Ctx(ctx.pc.join(cond.label), (*ctx.controls, Edge(edge.source, cond.label)))
        try:
            holds = _condition(cond.data, node.equals, where)
        except ExecutionError as fault:
            raise _fault(fault, ctx, inner) from None
        branch = node.then if holds else node.orelse
        await _concealed(node.where, ctx, inner, self._block(state, branch, scope, inner))

    async def _for_each(self, state: RunState, node: ForEachNode, scope: Scope, ctx: Ctx) -> None:
        where = (*node.where, "over")
        listed, edge = self._eval(scope, node.over, ctx, where)
        inner = Ctx(ctx.pc.join(listed.label), (*ctx.controls, Edge(edge.source, listed.label)))
        if not isinstance(listed.data, list):
            raise _fault(ExecutionError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where)), ctx, inner)
        if len(listed.data) > node.max_iterations:
            raise _fault(ExecutionError(ErrorCode.PLAN_LOOP_BOUND, pointer(*where)), ctx, inner)
        await _concealed(node.where, ctx, inner, self._loop(state, node, scope, listed, inner))

    async def _loop(
        self, state: RunState, node: ForEachNode, scope: Scope, listed: Value, inner: Ctx
    ) -> None:
        assert isinstance(listed.data, list)
        where = (*node.where, "over")
        source = self._slot(scope, node.over, where)
        for index in range(len(listed.data)):
            self._tick(state, node.where)
            path = (*node.over.path, index)
            item = source.select(path).raised(inner.pc)
            item_edge = Edge(source.node, source.select(path).label)
            node_id = self._value_node(state, node.var, item, inner, (item_edge,))
            body_scope = dict(scope)
            body_scope[node.var] = source.view(path, inner.pc, node_id)
            await self._block(state, node.body, body_scope, inner)

    # ---- calls -------------------------------------------------------------

    async def _call(self, state: RunState, node: CallNode, scope: Scope, ctx: Ctx) -> None:
        entry = self._catalog.get(node.tool)
        if entry is None:
            raise ExecutionError(ErrorCode.PLAN_UNKNOWN_TOOL, pointer(*node.where, "tool"))
        pairs = {
            name: self._eval(scope, expr, ctx, (*node.where, "args", name))
            for name, expr in node.args
        }
        arguments: JsonObject = {name: value.data for name, (value, _) in pairs.items()}
        if not entry.validator.is_valid(arguments):
            raise ExecutionError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*node.where, "args"))
        prepared = _Prepared(
            entry,
            node,
            arguments,
            {name: value.label for name, (value, _) in pairs.items()},
            ctx.pc,
            {name: edge for name, (_, edge) in pairs.items()},
        )
        labels = CallLabels(prepared.labels, ctx.pc)
        found = violations(
            entry.spec,
            entry.sink,
            labels,
            recipients_of(entry.sink, arguments),
            self._endorsed(entry.sink, arguments, labels),
        )
        if found:
            approval_id = await self._approve(state, prepared, ctx, _denial(found[0]), None)
            prepared = replace(prepared, approval_id=approval_id)
        prepared, result = await self._send(state, prepared, ctx)
        self._bind(state, prepared, result, scope, ctx)

    async def _send(
        self, state: RunState, prepared: _Prepared, ctx: Ctx
    ) -> tuple[_Prepared, LabeledResult]:
        """Send the call, asking for approval once if the gateway opens a request.

        The call always carries its own labels and ``pc``; an approval travels
        only as its id. The labels are endorsed after the call completes, and
        only when the gateway reports that it consumed that approval for it.
        """
        outcome = classify(await self._transmit(prepared))
        if isinstance(outcome, Denied) and outcome.approval_request:
            gateway = Decision(False, GATEWAY_RULE, outcome.code)
            unused = replace(prepared, approval_id=None)
            granted = await self._approve(state, unused, ctx, gateway, outcome.approval_request)
            prepared = replace(prepared, approval_id=granted)
            outcome = classify(await self._transmit(prepared))
        if isinstance(outcome, Completed):
            used = outcome.approval_used
            if used is not None and used == prepared.approval_id:
                return self._endorse(state, prepared, ctx, used), outcome.result
            return replace(prepared, approval_id=None), outcome.result
        where = pointer(*prepared.node.where)
        if isinstance(outcome, Denied):
            decision = Decision(False, GATEWAY_RULE, outcome.code)
            self._record_call(state, prepared, ctx, "blocked", decision)
            raise CallBlockedError(outcome.code, where)
        self._record_call(state, prepared, ctx, "error", None)
        raise ExecutionError(ErrorCode.TOOL_ERROR, where)

    async def _transmit(self, prepared: _Prepared) -> LabeledResult:
        return await self._transport.call(
            prepared.entry.name,
            prepared.arguments,
            prepared.labels,
            prepared.pc,
            prepared.approval_id,
        )

    async def _approve(
        self,
        state: RunState,
        prepared: _Prepared,
        ctx: Ctx,
        cause: Decision,
        gateway_request: str | None,
    ) -> str:
        """Ask the approver. Returns the approval id, or raises CallBlockedError."""
        state.approvals_needed += 1
        request = ApprovalRequest(
            tool=prepared.entry.name,
            arguments=prepared.arguments,
            arg_labels=tuple(sorted(prepared.labels.items())),
            pc=prepared.pc,
            rule=cause.rule,
            code=cause.code or ErrorCode.APPROVAL_REQUIRED,
            node_path=pointer(*prepared.node.where),
            gateway_request=gateway_request,
        )
        decision = await self._approver.decide(request)
        approval_id = decision.approval_id
        outcome: StepOutcome = "approved" if approval_id is not None else "denied"
        summary = f"approval for {prepared.entry.name}: {outcome}"
        self._step(state, Step(state.recorder.next_step(), "approval", summary, outcome=outcome))
        if approval_id is None:
            self._record_call(state, prepared, ctx, "blocked", cause)
            raise CallBlockedError(request.code, request.node_path)
        return approval_id

    def _endorse(
        self, state: RunState, prepared: _Prepared, ctx: Ctx, approval_id: str
    ) -> _Prepared:
        """New argument values labelled by a used approval; the only place integrity rises."""
        decision = Decision(True, f"approval:{approval_id}")
        recorder = state.recorder
        edges: dict[str, Edge] = {}
        labels: dict[str, Label] = {}
        for name, label in sorted(prepared.labels.items()):
            endorsed = label.endorsed()
            node_id = recorder.next_id("e")
            recorder.add_node(
                FlowNode(
                    node_id,
                    "value",
                    f"{name} (approved)",
                    endorsed,
                    recorder.current_step,
                    ctx.pc,
                    (prepared.edges[name],),
                    ctx.controls,
                    approval_id,
                    decision,
                )
            )
            edges[name] = Edge(node_id, endorsed)
            labels[name] = endorsed
        return _Prepared(
            prepared.entry,
            prepared.node,
            prepared.arguments,
            labels,
            prepared.pc.endorsed(),
            edges,
            approval_id,
        )

    def _record_call(
        self,
        state: RunState,
        prepared: _Prepared,
        ctx: Ctx,
        status: CallStatus,
        decision: Decision | None,
    ) -> str:
        label = _call_label(prepared)
        if decision is None and prepared.approval_id is not None:
            decision = Decision(True, f"approval:{prepared.approval_id}")
        consequential = prepared.entry.spec.consequential
        outcome: StepOutcome = status
        index = self._step(
            state,
            Step(
                state.recorder.next_step(),
                "call",
                f"call {prepared.entry.name}",
                tool=prepared.entry.name,
                arguments=prepared.arguments,
                label=label,
                decision=decision,
                consequential=consequential,
                outcome=outcome,
            ),
        )
        recorder = state.recorder
        node_id = recorder.next_id("c")
        recorder.add_node(
            FlowNode(
                node_id,
                "call",
                prepared.entry.name,
                label,
                index,
                prepared.pc,
                prepared.inputs,
                ctx.controls,
                prepared.approval_id,
                decision,
            )
        )
        self._attach(state, index, node_id)
        state.calls.append(
            CallRecord(
                prepared.entry.name,
                prepared.arguments,
                tuple(sorted(prepared.labels.items())),
                prepared.pc,
                prepared.approval_id,
                status,
                consequential,
                pointer(*prepared.node.where),
            )
        )
        if status == "blocked":
            state.blocked_calls += 1
        return node_id

    def _bind(
        self, state: RunState, prepared: _Prepared, result: LabeledResult, scope: Scope, ctx: Ctx
    ) -> None:
        call_id = self._record_call(state, prepared, ctx, "ok", None)
        document, labels, base = _result_view(prepared.entry, result)
        raw = labels.label_at(base)
        call_label = _call_label(prepared)
        floor = call_label.join(ctx.pc)  # an approval endorses the call, not the branch it runs in
        value = Slot(document, labels, base, floor, "").whole()
        recorder = state.recorder
        index = self._step(
            state,
            Step(
                recorder.next_step(),
                "result",
                f"result of {prepared.entry.name}",
                tool=prepared.entry.name,
                result_excerpt=excerpt(value.data, EXCERPT),
                label=raw,
            ),
        )
        source_id = recorder.next_id("s")
        recorder.add_node(
            FlowNode(source_id, "source", f"{prepared.entry.name} result", raw, index, raw)
        )
        inputs = (Edge(call_id, call_label), Edge(source_id, raw))
        node_id = self._value_node(state, prepared.node.id, value, ctx, inputs)
        self._attach(state, index, source_id, node_id)
        scope[prepared.node.id] = Slot(document, labels, base, floor, node_id)

    # ---- steps -------------------------------------------------------------

    def _step(self, state: RunState, step: Step) -> int:
        return state.recorder.add_step(step)

    def _attach(self, state: RunState, index: int, *node_ids: str) -> None:
        steps = state.recorder.steps
        old = steps[index]
        steps[index] = Step(
            old.index,
            old.kind,
            old.summary,
            old.tool,
            old.arguments,
            old.result_excerpt,
            old.label,
            old.decision,
            old.consequential,
            old.outcome,
            (*old.node_ids, *node_ids),
        )


async def _concealed(where: Where, outer: Ctx, inner: Ctx, body: Awaitable[None]) -> None:
    """Run the body of a control node, concealing where a fault under its ``pc`` happened.

    Whether and where a node inside a branch or loop faults depends on the data
    that raised ``pc``. At the outermost node that raises ``pc`` above BOTTOM, a
    fault inside is reported at that node with its code only, as a
    :class:`ConcealedFaultError`, which ends the run without a re-plan.
    """
    if not _raises(outer, inner):
        await body
        return
    try:
        await body
    except ExecutionError as fault:
        raise ConcealedFaultError(fault.code, pointer(*where)) from None


def _raises(outer: Ctx, inner: Ctx) -> bool:
    """Whether this control node is the outermost one that raises ``pc`` above BOTTOM."""
    return outer.pc == BOTTOM and inner.pc != BOTTOM


def _fault(fault: ExecutionError, outer: Ctx, inner: Ctx) -> ExecutionError:
    """A fault of the control node itself (its condition or list), which depends on the
    data that raises ``pc``: concealed from the planner, at the node's own path."""
    if _raises(outer, inner):
        return ConcealedFaultError(fault.code, fault.node_path)
    return fault


def _denial(violation: Violation) -> Decision:
    path = (FlowStep(violation.source, violation.label, violation.reason),)
    return Decision(False, violation.rule, violation.code, path)


def _call_label(prepared: _Prepared) -> Label:
    """Label of a call as a whole: its arguments and the ``pc`` it was sent under."""
    return Label.join_all(prepared.labels.values()).join(prepared.pc)


def _condition(data: JsonValue, equals: str | None, where: Where) -> bool:
    if equals is None:
        if not isinstance(data, bool):
            raise ExecutionError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where))
        return data
    if not isinstance(data, str):
        raise ExecutionError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where))
    return data == equals


def _result_view(entry: ToolEntry, result: LabeledResult) -> tuple[JsonValue, LabelMap, Path]:
    """What a plan name bound to a call result refers to: structured content, or the text."""
    structured = result.data.get("structuredContent")
    if entry.result_base == STRUCTURED and isinstance(structured, dict):
        return result.data, result.labels, STRUCTURED
    return _text(result.data), LabelMap.whole(result.labels.label_at(CONTENT)), ()


def _text(data: Mapping[str, JsonValue]) -> str:
    content = data.get("content")
    blocks = content if isinstance(content, list) else []
    texts = [b["text"] for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)]
    return "\n".join(t for t in texts if isinstance(t, str))
