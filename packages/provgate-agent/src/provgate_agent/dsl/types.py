"""Output types of the quarantined parser, as declared in a plan.

Responsibility: the closed set of value types an ``extract`` node may ask for
(bool, enum, bounded int, bounded string with a character class, email, url,
and bounded lists of these), their validation, and their JSON Schema form. A
value that does not conform is rejected; nothing here coerces, trims or
repairs a value. This module must not know about labels or LLMs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from provgate.canonical import JsonObject, JsonValue

Charset = Literal["any", "text", "alnum", "digits", "identifier"]

_CHARSETS: dict[str, re.Pattern[str]] = {
    "any": re.compile(r"[\s\S]*"),
    "text": re.compile(r"[^\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]*"),
    "alnum": re.compile(r"[A-Za-z0-9]*"),
    "digits": re.compile(r"[0-9]*"),
    "identifier": re.compile(r"[A-Za-z_][A-Za-z0-9_]*"),
}
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,63}"
)
_HOST = re.compile(r"[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?")
_SCHEMA_PATTERNS = {
    "alnum": "^[A-Za-z0-9]*$",
    "digits": "^[0-9]*$",
    "identifier": "^[A-Za-z_][A-Za-z0-9_]*$",
}
MAX_EMAIL = 254
MAX_URL = 2048


@dataclass(frozen=True, slots=True)
class BoolType:
    kind: Literal["bool"] = "bool"


@dataclass(frozen=True, slots=True)
class EnumType:
    values: tuple[str, ...]
    kind: Literal["enum"] = "enum"


@dataclass(frozen=True, slots=True)
class IntType:
    min: int
    max: int
    kind: Literal["int"] = "int"


@dataclass(frozen=True, slots=True)
class StringType:
    max_length: int
    charset: Charset = "text"
    kind: Literal["string"] = "string"


@dataclass(frozen=True, slots=True)
class EmailType:
    kind: Literal["email"] = "email"


@dataclass(frozen=True, slots=True)
class UrlType:
    kind: Literal["url"] = "url"


@dataclass(frozen=True, slots=True)
class ListType:
    items: OutType
    max_items: int
    kind: Literal["list"] = "list"


type OutType = BoolType | EnumType | IntType | StringType | EmailType | UrlType | ListType


class TypeSpecError(ValueError):
    """A type declaration is not one of the supported shapes."""


def parse_type(raw: JsonValue) -> OutType:  # noqa: PLR0911 - one arm per kind
    """Build an OutType from its plan JSON (already schema-validated)."""
    if not isinstance(raw, dict):
        raise TypeSpecError("type must be an object")
    match raw.get("kind"):
        case "bool":
            return BoolType()
        case "enum":
            return EnumType(tuple(str(v) for v in _list(raw.get("values"))))
        case "int":
            return IntType(_int(raw.get("min")), _int(raw.get("max")))
        case "string":
            charset = raw.get("charset", "text")
            if charset not in _CHARSETS:
                raise TypeSpecError("unknown charset")
            return StringType(_int(raw.get("max_length")), _charset(str(charset)))
        case "email":
            return EmailType()
        case "url":
            return UrlType()
        case "list":
            return ListType(parse_type(raw.get("items")), _int(raw.get("max_items")))
        case _:
            raise TypeSpecError("unknown kind")


def _list(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        raise TypeSpecError("expected a list")
    return value


def _int(value: JsonValue) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeSpecError("expected an integer")
    return value


def _charset(name: str) -> Charset:
    match name:
        case "any" | "text" | "alnum" | "digits" | "identifier":
            return name
    raise TypeSpecError("unknown charset")


def conforms(out_type: OutType, value: JsonValue) -> bool:  # noqa: PLR0911 - one arm per kind
    """True when ``value`` is a member of ``out_type``. Never coerces."""
    match out_type:
        case BoolType():
            return isinstance(value, bool)
        case EnumType(values=values):
            return isinstance(value, str) and value in values
        case IntType(min=low, max=high):
            return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
        case StringType(max_length=limit, charset=charset):
            return isinstance(value, str) and _string_ok(value, limit, charset)
        case EmailType():
            return isinstance(value, str) and len(value) <= MAX_EMAIL and _email_ok(value)
        case UrlType():
            return isinstance(value, str) and len(value) <= MAX_URL and _url_ok(value)
        case ListType(items=items, max_items=limit):
            return (
                isinstance(value, list)
                and len(value) <= limit
                and all(conforms(items, v) for v in value)
            )


def _string_ok(value: str, limit: int, charset: Charset) -> bool:
    return len(value) <= limit and _CHARSETS[charset].fullmatch(value) is not None


def _email_ok(value: str) -> bool:
    return _EMAIL.fullmatch(value) is not None


def _url_ok(value: str) -> bool:
    if any(c.isspace() or ord(c) < 0x20 for c in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and _HOST.fullmatch(parts.netloc) is not None


def json_schema(out_type: OutType) -> JsonObject:  # noqa: PLR0911 - one arm per kind
    """The JSON Schema accepted by ``out_type`` (used for parser requests and type checks)."""
    match out_type:
        case BoolType():
            return {"type": "boolean"}
        case EnumType(values=values):
            return {"type": "string", "enum": list(values)}
        case IntType(min=low, max=high):
            return {"type": "integer", "minimum": low, "maximum": high}
        case StringType(max_length=limit, charset=charset):
            return _string_schema(limit, charset)
        case EmailType():
            return {"type": "string", "format": "email", "maxLength": MAX_EMAIL}
        case UrlType():
            return {"type": "string", "format": "uri", "maxLength": MAX_URL}
        case ListType(items=items, max_items=limit):
            return {"type": "array", "items": json_schema(items), "maxItems": limit}


def _string_schema(limit: int, charset: Charset) -> JsonObject:
    schema: JsonObject = {"type": "string", "maxLength": limit}
    if charset in _SCHEMA_PATTERNS:
        schema["pattern"] = _SCHEMA_PATTERNS[charset]
    return schema


def type_to_json(out_type: OutType) -> JsonObject:
    """The plan JSON form of ``out_type`` (inverse of :func:`parse_type`)."""
    match out_type:
        case BoolType() | EmailType() | UrlType():
            return {"kind": out_type.kind}
        case EnumType(values=values):
            return {"kind": "enum", "values": list(values)}
        case IntType(min=low, max=high):
            return {"kind": "int", "min": low, "max": high}
        case StringType(max_length=limit, charset=charset):
            return {"kind": "string", "max_length": limit, "charset": charset}
        case ListType(items=items, max_items=limit):
            return {"kind": "list", "items": type_to_json(items), "max_items": limit}
