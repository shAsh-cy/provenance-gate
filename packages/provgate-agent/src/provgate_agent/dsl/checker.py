"""Static checks on a plan before any tool call.

Responsibility: walk a schema-valid plan once and enforce, with a fixed error
code and the node path: unique ids; every reference defined before use, with
block scoping for ``if`` branches and the ``for_each`` variable; every tool in
the approved list; argument types against the pinned ``inputSchema`` (literals
fully, references where the type is known); ``if`` conditions and ``for_each``
sources of a usable type; loop bounds within the caps; an ``answer`` on every
way through the plan, because a run without one tells the user nothing. The same walk computes a
static lower bound of every value's label (from the tool specs) and reports the
calls that must violate P-T or P-F whatever the data; the caller decides
whether those are rejected. This module must not call tools or LLMs.

Static labels are lower bounds: a call result is labelled at least as its spec
says (the gateway only restricts further), an ``extract`` is at least the join
of its inputs, and ``pc`` is at least the join of enclosing conditions. A call
whose lower bound already violates a rule violates it for every possible run.
Two approximations are documented in ADR 0030: list items take the label of
their list node, and recipients are known only when written as literals.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from provgate.canonical import JsonObject, JsonValue
from provgate.errors import ErrorCode
from provgate.jsonpath import Path
from provgate.labels import BOTTOM, Label

from provgate_agent.catalog import ToolCatalog, ToolEntry
from provgate_agent.dsl.ast import (
    AnswerNode,
    CallNode,
    ExtractNode,
    ForEachNode,
    IfNode,
    LetNode,
    Lit,
    Node,
    Placeholder,
    Plan,
    Ref,
    Segment,
    Where,
)
from provgate_agent.dsl.types import json_schema
from provgate_agent.errors import StaticCheckError, pointer
from provgate_agent.policy import (
    CallLabels,
    Endorse,
    Violation,
    recipients_known,
    recipients_of,
    trusted_action_violations,
    user_endorsed,
    violations,
)

TEXT_SCHEMA: JsonObject = {"type": "string"}


@dataclass(frozen=True, slots=True)
class CheckLimits:
    max_loop_iterations: int = 50
    """Cap on one ``for_each``'s ``max_iterations``."""
    max_total_iterations: int = 500
    """Cap on the product of nested ``for_each`` bounds."""


@dataclass(frozen=True, slots=True)
class Known:
    """A value known at check time (a literal written in the plan)."""

    value: JsonValue


@dataclass(frozen=True, slots=True)
class StaticInfo:
    """What the checker knows about a value: its schema, a label lower bound, maybe its value."""

    schema: JsonObject | None
    floor: Label
    known: Known | None = None
    origin: ToolEntry | None = None
    origin_path: Path = ()

    @property
    def label(self) -> Label:
        if self.origin is None:
            return self.floor
        return self.origin.static_label(self.origin_path).join(self.floor)

    def select(self, segment: Segment) -> StaticInfo | None:
        """The info of a child node, or None when the child cannot exist."""
        known = self.known
        if known is not None:
            child = _child(known.value, segment)
            if child is None:
                return None
            known = child
        return StaticInfo(
            _sub_schema(self.schema, segment),
            self.floor,
            known,
            self.origin,
            (*self.origin_path, segment),
        )

    def raised(self, pc: Label) -> StaticInfo:
        return StaticInfo(
            self.schema, self.floor.join(pc), self.known, self.origin, self.origin_path
        )


@dataclass(frozen=True, slots=True)
class FlowFinding:
    """A call that must violate a sink rule, with the node path of the call."""

    where: str
    tool: str
    violation: Violation


@dataclass(frozen=True, slots=True)
class CheckReport:
    flow: tuple[FlowFinding, ...]

    def reject_flow(self) -> None:
        """Raise ``PLAN_STATIC_FLOW`` at the earliest offending call, if any."""
        if self.flow:
            raise StaticCheckError(ErrorCode.PLAN_STATIC_FLOW, self.flow[0].where)


@dataclass(slots=True)
class _Ctx:
    pc: Label
    loop_product: int


@dataclass(slots=True)
class _Walk:
    catalog: ToolCatalog
    limits: CheckLimits
    endorse: Endorse
    ids: set[str] = field(default_factory=set)
    flow: list[FlowFinding] = field(default_factory=list)


class PlanChecker:
    """Runs every static check. Build once per runtime; ``check`` is reentrant."""

    def __init__(
        self, catalog: ToolCatalog, limits: CheckLimits, endorse: Endorse = user_endorsed
    ) -> None:
        """``endorse`` is the interpreter's rule for recipients the user named (ADR 0063)."""
        self._catalog = catalog
        self._limits = limits
        self._endorse = endorse

    def check(self, plan: Plan) -> CheckReport:
        """Raise StaticCheckError on the earliest structural problem; report flow findings."""
        walk = _Walk(self._catalog, self._limits, self._endorse)
        _block(walk, plan.body, {}, _Ctx(BOTTOM, 1))
        if not _answers(plan.body):
            raise StaticCheckError(ErrorCode.PLAN_INVALID, pointer("body"))
        return CheckReport(tuple(walk.flow))


type Scope = dict[str, StaticInfo]


def _answers(nodes: tuple[Node, ...]) -> bool:
    """Whether every way through ``nodes`` runs an answer. A loop may run zero times."""
    return any(
        isinstance(n, AnswerNode)
        or (isinstance(n, IfNode) and _answers(n.then) and _answers(n.orelse))
        for n in nodes
    )


def _block(walk: _Walk, nodes: tuple[Node, ...], outer: Scope, ctx: _Ctx) -> None:
    scope = dict(outer)
    for node in nodes:
        _node(walk, node, scope, ctx)


def _node(walk: _Walk, node: Node, scope: Scope, ctx: _Ctx) -> None:
    match node:
        case CallNode():
            _call(walk, node, scope, ctx)
        case ExtractNode():
            sources = [
                _resolve(r, scope, (*node.where, "from", i)) for i, r in enumerate(node.sources)
            ]
            floor = Label.join_all([s.label for s in sources]).join(ctx.pc)
            _define(walk, scope, node.id, node.where, StaticInfo(json_schema(node.out_type), floor))
        case LetNode():
            info = _expr(node.value, scope, (*node.where, "value"))
            _define(walk, scope, node.id, node.where, info.raised(ctx.pc))
        case IfNode():
            _if(walk, node, scope, ctx)
        case ForEachNode():
            _for_each(walk, node, scope, ctx)
        case AnswerNode():
            for part in node.parts:
                if isinstance(part, Placeholder):
                    _resolve(part.ref, scope, (*node.where, "template"))


def _define(walk: _Walk, scope: Scope, name: str, where: Where, info: StaticInfo) -> None:
    if name in walk.ids:
        raise StaticCheckError(ErrorCode.PLAN_INVALID, pointer(*where, "id"))
    walk.ids.add(name)
    scope[name] = info


def _resolve(ref: Ref, scope: Scope, where: Where) -> StaticInfo:
    info = scope.get(ref.name)
    if info is None:
        raise StaticCheckError(ErrorCode.PLAN_UNDEFINED_VARIABLE, pointer(*where))
    for segment in ref.path:
        child = info.select(segment)
        if child is None:
            raise StaticCheckError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where))
        info = child
    return info


def _expr(expr: Ref | Lit, scope: Scope, where: Where) -> StaticInfo:
    if isinstance(expr, Lit):
        return StaticInfo(None, BOTTOM, Known(expr.value))
    return _resolve(expr, scope, where)


# ---- calls -------------------------------------------------------------------


def _call(walk: _Walk, node: CallNode, scope: Scope, ctx: _Ctx) -> None:
    entry = walk.catalog.get(node.tool)
    if entry is None:
        raise StaticCheckError(ErrorCode.PLAN_UNKNOWN_TOOL, pointer(*node.where, "tool"))
    args = {
        name: _expr(expr, scope, (*node.where, "args", name)).raised(ctx.pc)
        for name, expr in node.args
    }
    _check_args(entry, args, node.where)
    _flow(walk, entry, args, ctx.pc, node.where)
    floor = Label.join_all([a.label for a in args.values()]).join(ctx.pc)
    schema = entry.definition.output_schema or TEXT_SCHEMA
    _define(walk, scope, node.id, node.where, StaticInfo(schema, floor, None, entry))


def _check_args(entry: ToolEntry, args: dict[str, StaticInfo], where: Where) -> None:
    schema = entry.definition.input_schema
    required = schema.get("required", [])
    for name in required if isinstance(required, list) else []:
        if isinstance(name, str) and name not in args:
            raise StaticCheckError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where, "args"))
    closed = schema.get("additionalProperties") is False
    for name, info in args.items():
        param = _param_schema(schema, name)
        unknown = closed and param is None
        if unknown or (info.known is None and not _compatible(info.schema, param)):
            raise StaticCheckError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where, "args", name))
    literals: JsonObject = {n: a.known.value for n, a in args.items() if a.known is not None}
    for keyword, path in entry.validator.error_locations(literals):
        if not (keyword == "required" and path == ()):
            raise StaticCheckError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where, "args", *path))


def _flow(
    walk: _Walk, entry: ToolEntry, args: dict[str, StaticInfo], pc: Label, where: Where
) -> None:
    literals: JsonObject = {n: a.known.value for n, a in args.items() if a.known is not None}
    labels = CallLabels({name: info.label for name, info in args.items()}, pc)
    if recipients_known(entry.sink, args, literals):
        recipients = recipients_of(entry.sink, literals)
        endorsed = walk.endorse(entry.sink, literals, labels)
        found = violations(entry.spec, entry.sink, labels, recipients, endorsed)
    else:
        found = trusted_action_violations(entry.spec, entry.sink, labels)
    for violation in found:
        walk.flow.append(FlowFinding(pointer(*where), entry.name, violation))


# ---- control -----------------------------------------------------------------


def _if(walk: _Walk, node: IfNode, scope: Scope, ctx: _Ctx) -> None:
    where = (*node.where, "cond")
    cond = _resolve(node.cond, scope, where)
    if not _condition_ok(cond.schema, node.equals):
        raise StaticCheckError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*where))
    inner = _Ctx(ctx.pc.join(cond.label), ctx.loop_product)
    _block(walk, node.then, scope, inner)
    _block(walk, node.orelse, scope, inner)


def _condition_ok(schema: JsonObject | None, equals: str | None) -> bool:
    kinds = _types(schema)
    if kinds is None:
        return True
    if equals is None:
        return kinds == {"boolean"}
    allowed = schema.get("enum") if schema is not None else None
    if isinstance(allowed, list):
        return equals in allowed
    return "string" in kinds


def _for_each(walk: _Walk, node: ForEachNode, scope: Scope, ctx: _Ctx) -> None:
    over = _resolve(node.over, scope, (*node.where, "over"))
    kinds = _types(over.schema)
    if kinds is not None and "array" not in kinds:
        raise StaticCheckError(ErrorCode.PLAN_TYPE_MISMATCH, pointer(*node.where, "over"))
    product = ctx.loop_product * node.max_iterations
    limits = walk.limits
    if node.max_iterations > limits.max_loop_iterations or product > limits.max_total_iterations:
        raise StaticCheckError(ErrorCode.PLAN_LOOP_BOUND, pointer(*node.where, "max_iterations"))
    inner = _Ctx(ctx.pc.join(over.label), product)
    item = StaticInfo(_sub_schema(over.schema, 0), over.floor, None, over.origin, over.origin_path)
    body_scope = dict(scope)
    _define(walk, body_scope, node.var, node.where, item.raised(inner.pc))
    _block(walk, node.body, body_scope, inner)


# ---- schemas -----------------------------------------------------------------


def _child(value: JsonValue, segment: Segment) -> Known | None:
    if isinstance(segment, int) and isinstance(value, list) and 0 <= segment < len(value):
        return Known(value[segment])
    if isinstance(segment, str) and isinstance(value, dict) and segment in value:
        return Known(value[segment])
    return None


def _sub_schema(schema: JsonObject | None, segment: Segment) -> JsonObject | None:
    if schema is None:
        return None
    if isinstance(segment, int):
        items = schema.get("items")
        return items if isinstance(items, dict) else None
    properties = schema.get("properties")
    child = properties.get(segment) if isinstance(properties, dict) else None
    return child if isinstance(child, dict) else None


def _param_schema(schema: JsonObject, name: str) -> JsonObject | None:
    child = _sub_schema(schema, name)
    if child is not None:
        return child
    extra = schema.get("additionalProperties")
    return extra if isinstance(extra, dict) else None


def _types(schema: JsonObject | None) -> set[str] | None:
    if schema is None:
        return None
    declared = schema.get("type")
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return {t for t in declared if isinstance(t, str)}
    return None


def _compatible(value: JsonObject | None, param: JsonObject | None) -> bool:
    """False only when the value's declared types cannot satisfy the parameter's."""
    have, want = _types(value), _types(param)
    if have is None or want is None:
        return True
    if "number" in want:
        want = want | {"integer"}
    if not have <= want:
        return False
    return _enum_compatible(value, param)


def _enum_compatible(value: JsonObject | None, param: JsonObject | None) -> bool:
    have = value.get("enum") if value is not None else None
    want = param.get("enum") if param is not None else None
    if not isinstance(want, list):
        return True
    return isinstance(have, list) and all(v in want for v in have)
