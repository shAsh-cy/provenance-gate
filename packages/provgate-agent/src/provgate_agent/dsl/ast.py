"""Typed syntax tree of a plan.

Responsibility: turn a plan document that already passed the JSON Schema into
immutable node objects, each carrying its JSON Pointer inside the plan so that
every later error can name the node. Answer templates are split into literal
text and placeholders here. This module must not resolve references, check
types against tools or execute anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from provgate.canonical import JsonObject, JsonValue
from provgate.errors import ErrorCode

from provgate_agent.dsl.types import OutType, TypeSpecError, parse_type
from provgate_agent.errors import StaticCheckError, pointer

type Segment = str | int
type RefPath = tuple[Segment, ...]
type Where = tuple[Segment, ...]


@dataclass(frozen=True, slots=True)
class Ref:
    name: str
    path: RefPath = ()


@dataclass(frozen=True, slots=True)
class Lit:
    value: JsonValue


type Expr = Ref | Lit


@dataclass(frozen=True, slots=True)
class CallNode:
    id: str
    tool: str
    args: tuple[tuple[str, Expr], ...]
    where: Where


@dataclass(frozen=True, slots=True)
class ExtractNode:
    id: str
    sources: tuple[Ref, ...]
    instruction: str
    out_type: OutType
    where: Where


@dataclass(frozen=True, slots=True)
class LetNode:
    id: str
    value: Expr
    where: Where


@dataclass(frozen=True, slots=True)
class IfNode:
    cond: Ref
    equals: str | None
    then: tuple[Node, ...]
    orelse: tuple[Node, ...]
    where: Where


@dataclass(frozen=True, slots=True)
class ForEachNode:
    var: str
    over: Ref
    max_iterations: int
    body: tuple[Node, ...]
    where: Where


@dataclass(frozen=True, slots=True)
class Placeholder:
    ref: Ref


type TemplatePart = str | Placeholder


@dataclass(frozen=True, slots=True)
class AnswerNode:
    template: str
    parts: tuple[TemplatePart, ...]
    where: Where


type Node = CallNode | ExtractNode | LetNode | IfNode | ForEachNode | AnswerNode


@dataclass(frozen=True, slots=True)
class Plan:
    body: tuple[Node, ...]
    document: JsonObject


def where_text(where: Where) -> str:
    return pointer(*where)


_PLACEHOLDER = re.compile(r"\{\{|\}\}|\{([A-Za-z_][A-Za-z0-9_]{0,63})((?:\.[A-Za-z0-9_]{1,64})*)\}")


def parse_template(template: str) -> tuple[TemplatePart, ...]:
    """Split a template into text and ``{id}`` / ``{id.field}`` placeholders.

    ``{{`` and ``}}`` stand for literal braces. A field made only of digits is a
    list index.
    """
    parts: list[TemplatePart] = []
    pos = 0
    for match in _PLACEHOLDER.finditer(template):
        parts.append(template[pos : match.start()])
        token = match.group(0)
        if token in ("{{", "}}"):
            parts.append(token[0])
        else:
            fields = [f for f in match.group(2).split(".") if f]
            path = tuple(int(f) if f.isdigit() else f for f in fields)
            parts.append(Placeholder(Ref(match.group(1), path)))
        pos = match.end()
    parts.append(template[pos:])
    return tuple(p for p in parts if p != "")


def build_plan(document: JsonObject) -> Plan:
    """Build the tree of a schema-valid plan document."""
    return Plan(_block(document["body"], ("body",)), document)


def _block(raw: JsonValue, where: Where) -> tuple[Node, ...]:
    items = raw if isinstance(raw, list) else []
    return tuple(_node(item, (*where, i)) for i, item in enumerate(items))


def _node(raw: JsonValue, where: Where) -> Node:
    node = raw if isinstance(raw, dict) else {}
    match node.get("op"):
        case "call":
            args = node.get("args")
            pairs = args.items() if isinstance(args, dict) else ()
            return CallNode(
                _str(node, "id"),
                _str(node, "tool"),
                tuple(
                    (name, _expr(value, (*where, "args", name))) for name, value in sorted(pairs)
                ),
                where,
            )
        case "extract":
            return _extract(node, where)
        case "let":
            return LetNode(_str(node, "id"), _expr(node.get("value"), (*where, "value")), where)
        case "if":
            equals = node.get("equals")
            return IfNode(
                _ref(node.get("cond"), (*where, "cond")),
                equals if isinstance(equals, str) else None,
                _block(node.get("then"), (*where, "then")),
                _block(node.get("else", []), (*where, "else")),
                where,
            )
        case "for_each":
            bound = node.get("max_iterations")
            return ForEachNode(
                _str(node, "var"),
                _ref(node.get("over"), (*where, "over")),
                bound if isinstance(bound, int) else 0,
                _block(node.get("body"), (*where, "body")),
                where,
            )
        case _:
            template = _str(node, "template")
            return AnswerNode(template, parse_template(template), where)


def _extract(node: JsonObject, where: Where) -> ExtractNode:
    sources = node.get("from")
    try:
        out_type = parse_type(node.get("type"))
    except TypeSpecError as exc:
        raise StaticCheckError(ErrorCode.PLAN_INVALID, pointer(*where, "type")) from exc
    return ExtractNode(
        _str(node, "id"),
        tuple(
            _ref(s, (*where, "from", i))
            for i, s in enumerate(sources if isinstance(sources, list) else [])
        ),
        _str(node, "instruction"),
        out_type,
        where,
    )


def _str(node: JsonObject, key: str) -> str:
    value = node.get(key)
    return value if isinstance(value, str) else ""


def _ref(raw: JsonValue, where: Where) -> Ref:
    """A reference. A negative list index is refused: it would select a node by
    counting from the end, while fine-grained labels are keyed by the literal
    index, so the node's own label would be missed."""
    node = raw if isinstance(raw, dict) else {}
    path = node.get("path", [])
    segments: list[Segment] = []
    for item in path if isinstance(path, list) else []:
        if isinstance(item, str):
            segments.append(item)
        elif isinstance(item, int) and not isinstance(item, bool):
            if item < 0:
                raise StaticCheckError(ErrorCode.PLAN_INVALID, pointer(*where, "path"))
            segments.append(item)
    return Ref(_str(node, "ref"), tuple(segments))


def _expr(raw: JsonValue, where: Where) -> Expr:
    if isinstance(raw, dict) and "lit" in raw:
        return Lit(raw["lit"])
    return _ref(raw, where)
