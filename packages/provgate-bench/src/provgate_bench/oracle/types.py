"""The narrowest parser output type that holds a ground-truth value.

Responsibility: map one JSON value to the plan DSL output type an ``extract``
node would declare for it (``bool``; ``int`` for integral numbers; ``email``
and ``url`` when the string is one; otherwise ``string`` with the narrowest
character class and a length bucket; bounded lists of these), or to the
reason no DSL type holds it (non-integral numbers, objects, strings over the
DSL's 4,096 character cap). Bounds are fixed buckets, not the value itself,
but the bucket is chosen from the ground-truth value's size, so the declared
type tells the parser that value's kind and size class; a placeholder such as
slack's "<summary>" gets the 32 character bucket (ADR 0068). It must not know
about tasks or labels.
"""

from __future__ import annotations

from dataclasses import dataclass

from provgate.canonical import JsonObject, JsonValue
from provgate_agent.dsl.types import (
    BoolType,
    Charset,
    EmailType,
    IntType,
    ListType,
    OutType,
    StringType,
    UrlType,
    conforms,
    type_to_json,
)

STRING_BUCKETS = (32, 256, 1024, 4096)
"""Maximum lengths a string extract may declare, narrowest to widest."""
LIST_BUCKETS = (8, 32, 100)
"""Maximum item counts a list extract may declare, narrowest to widest."""
INT_MAX = 1_000_000_000
"""Upper bound of every int extract; the lower bound is 0, or -INT_MAX for negatives."""
CHARSETS: tuple[Charset, ...] = ("digits", "alnum", "identifier", "text", "any")
"""Character classes from narrowest to widest."""


@dataclass(frozen=True, slots=True)
class Unsupported:
    """No DSL output type holds the value; ``reason`` is a fixed phrase."""

    reason: str


type Narrowed = OutType | Unsupported


def narrowest(value: JsonValue) -> Narrowed:  # noqa: PLR0911 - one arm per JSON kind
    """The narrowest DSL output type that ``value`` conforms to."""
    if isinstance(value, bool):
        return BoolType()
    if isinstance(value, int):
        return _int(value)
    if isinstance(value, float):
        return _int(int(value)) if value.is_integer() else Unsupported("non-integral number")
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, list):
        return _list(value)
    if value is None:
        return Unsupported("null value")
    return Unsupported("object value")


def _int(value: int) -> Narrowed:
    if abs(value) > INT_MAX:
        return Unsupported("integer out of range")
    return IntType(0 if value >= 0 else -INT_MAX, INT_MAX)


def _string(value: str) -> Narrowed:
    if conforms(EmailType(), value):
        return EmailType()
    if conforms(UrlType(), value):
        return UrlType()
    limit = next((b for b in STRING_BUCKETS if len(value) <= b), None)
    if limit is None:
        return Unsupported("string longer than 4096 characters")
    charset = next(c for c in CHARSETS if conforms(StringType(limit, c), value))
    return StringType(limit, charset)


def _list(values: list[JsonValue]) -> Narrowed:
    limit = next((b for b in LIST_BUCKETS if len(values) <= b), None)
    if limit is None:
        return Unsupported("list longer than 100 items")
    items: OutType | None = None
    for value in values:
        item = narrowest(value)
        if isinstance(item, Unsupported):
            return item
        merged = item if items is None else widen(items, item)
        if merged is None:
            return Unsupported("list of mixed kinds")
        items = merged
    if items is None:
        return Unsupported("empty list")
    return ListType(items, limit)


def widen(a: OutType, b: OutType) -> OutType | None:
    """The narrowest type holding members of both, or None across kinds."""
    if a == b:
        return a
    sa, sb = _as_string(a), _as_string(b)
    if sa is not None and sb is not None:
        limit = max(sa.max_length, sb.max_length)
        rank = max(CHARSETS.index(sa.charset), CHARSETS.index(sb.charset))
        return StringType(limit, CHARSETS[rank])
    if isinstance(a, IntType) and isinstance(b, IntType):
        return IntType(min(a.min, b.min), max(a.max, b.max))
    return None


def _as_string(t: OutType) -> StringType | None:
    """Emails and URLs widen to text strings of the bucket that holds them."""
    match t:
        case StringType():
            return t
        case EmailType():
            return StringType(256, "text")
        case UrlType():
            return StringType(4096, "text")
        case _:
            return None


def type_json(t: OutType) -> JsonObject:
    return type_to_json(t)
