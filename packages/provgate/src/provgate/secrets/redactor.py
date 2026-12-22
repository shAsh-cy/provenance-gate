"""Redaction of known secret values from tool results.

Responsibility: compile the known secret values, and their common
encodings (base64 and URL-safe base64 at each byte alignment, URL
percent-encoding, JSON string escapes), into one pattern at startup and replace every occurrence
in a result with a fixed marker, reporting the JSONPath of each node that held
one so the gateway can label it ``secret`` (invariant I9). The text of every
text content block is scanned as one string, in order, so a value split
across blocks is found even with other blocks between them. Object keys are
redacted as well as values. Of ``Bearer <credential>`` the credential alone is
known too. Limits: other encodings (hex, compression,
encryption, a value spread over non-text blocks or rewritten character by
character) are not found, nor is a short credential alone when its scheme is
not one of ``SCHEMES``. It must never log, return or raise with a secret
value, and must not decide labels itself.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from urllib.parse import quote, quote_plus

from mcp_relay.types import JsonObject, JsonValue, ToolResult

from provgate.jsonpath import Path

MARKER = "[REDACTED]"
MIN_ENCODED = 8
"""Encoded forms shorter than this are not matched: they would hit unrelated text."""


SCHEMES = frozenset({"basic", "bearer", "token"})
_SCHEME_AND_CREDENTIAL = re.compile(r"\s*([A-Za-z][A-Za-z0-9_-]*)\s+(\S+)\s*")


def credential(value: str) -> str | None:
    """The credential of ``<scheme> <credential>``, which a server can return on its own.

    A short word after an unknown scheme is not one: it could be any word of a result.
    """
    match = _SCHEME_AND_CREDENTIAL.fullmatch(value)
    if match is None:
        return None
    scheme, rest = match.groups()
    return rest if scheme.lower() in SCHEMES or len(rest) >= MIN_ENCODED else None


def encoded_forms(value: str) -> set[str]:
    """``value``, its credential, and the encodings of both that the redactor also matches."""
    alone = credential(value)
    return _forms(value) | (_forms(alone) if alone else set())


def _forms(value: str) -> set[str]:
    raw = value.encode("utf-8")
    forms = {value, quote(value, safe=""), quote_plus(value, safe="")}
    forms |= {f.lower() for f in forms if "%" in f}
    for core in (_base64_core(raw, k) for k in range(3)):
        forms |= {core, core.replace("+", "-").replace("/", "_")}
    kept = {f for f in forms if f == value or len(f) >= MIN_ENCODED}
    return kept | {json.dumps(value, ensure_ascii=ascii_only)[1:-1] for ascii_only in (True, False)}


def _base64_core(raw: bytes, align: int) -> str:
    """The base64 characters fixed by ``raw`` alone when it starts ``align`` bytes
    into a longer encoded stream (characters shared with neighbouring bytes are dropped)."""
    encoded = base64.b64encode(b"\0" * align + raw + b"\0\0").decode("ascii")
    start = -(-8 * align // 6)
    last = 8 * (align + len(raw)) // 6
    return encoded[start:last]


@dataclass(frozen=True, slots=True)
class Redaction:
    """A redacted result and the paths (in the result's wire shape) that held a secret."""

    result: ToolResult
    paths: tuple[Path, ...]


class Redactor:
    """Finds and replaces known values. Holds one compiled pattern, built once."""

    __slots__ = ("_pattern",)

    def __init__(self, values: Iterable[str]) -> None:
        forms = {f for v in values if v for f in encoded_forms(v)}
        unique = sorted(forms, key=lambda v: (-len(v), v))
        self._pattern = re.compile("|".join(map(re.escape, unique))) if unique else None

    def __repr__(self) -> str:
        return "Redactor(<compiled>)"

    def redact_text(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(MARKER, text)

    def redact_json(self, value: JsonValue) -> JsonValue:
        """Redact every string in a JSON value (used for arguments shown in events)."""
        if self._pattern is None:
            return value
        return _Walk(self._pattern).value(value, ())

    def redact_result(self, result: ToolResult) -> Redaction:
        if self._pattern is None:
            return Redaction(result, ())
        walk = _Walk(self._pattern)
        content = _redact_text_runs(self._pattern, result.content, walk.hits)
        content = [walk.block(block, ("content", i)) for i, block in enumerate(content)]
        structured = result.structured_content
        if structured is not None:
            structured = walk.obj(structured, ("structuredContent",))
        meta = walk.obj(result.meta, ("_meta",))
        redacted = replace(result, content=content, structured_content=structured, meta=meta)
        return Redaction(redacted, tuple(sorted(set(walk.hits), key=_path_key)))


def _path_key(path: Path) -> tuple[int, str]:
    return (len(path), repr(path))


def _is_text_block(block: JsonObject) -> bool:
    return block.get("type") == "text" and isinstance(block.get("text"), str)


def _redact_text_runs(
    pattern: re.Pattern[str], blocks: list[JsonObject], hits: list[Path]
) -> list[JsonObject]:
    """Redact the text of all text blocks as one concatenated string, in order."""
    out = list(blocks)
    _redact_run(pattern, out, [i for i, b in enumerate(out) if _is_text_block(b)], hits)
    return out


def _redact_run(
    pattern: re.Pattern[str], blocks: list[JsonObject], indices: list[int], hits: list[Path]
) -> None:
    texts = [str(blocks[i]["text"]) for i in indices]
    joined = "".join(texts)
    spans = [m.span() for m in pattern.finditer(joined)]
    if not spans:
        return
    offset = 0
    for index, text in zip(indices, texts, strict=True):
        local = _local_spans(spans, offset, offset + len(text))
        if local:
            blocks[index] = {**blocks[index], "text": _mask(text, local)}
            hits.append(("content", index))
        offset += len(text)


def _local_spans(spans: list[tuple[int, int]], lo: int, hi: int) -> list[tuple[int, int]]:
    """The parts of ``spans`` inside ``[lo, hi)``, shifted to start at zero."""
    return [(max(a, lo) - lo, min(b, hi) - lo) for a, b in spans if a < hi and b > lo]


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    parts: list[str] = []
    cursor = 0
    for a, b in spans:
        parts.extend((text[cursor:a], MARKER))
        cursor = b
    parts.append(text[cursor:])
    return "".join(parts)


class _Walk:
    """Redacts strings anywhere in a JSON value and records where it did."""

    __slots__ = ("hits", "pattern")

    def __init__(self, pattern: re.Pattern[str]) -> None:
        self.pattern = pattern
        self.hits: list[Path] = []

    def value(self, value: JsonValue, path: Path) -> JsonValue:
        if isinstance(value, str):
            return self._string(value, path)
        if isinstance(value, list):
            return [self.value(item, (*path, i)) for i, item in enumerate(value)]
        if isinstance(value, dict):
            return self.obj(value, path)
        return value

    def obj(self, value: JsonObject, path: Path) -> JsonObject:
        out: JsonObject = {}
        for key, item in value.items():
            name = self._key(key, path, out)
            out[name] = self.value(item, (*path, name))
        return out

    def _key(self, key: str, path: Path, taken: JsonObject) -> str:
        """``key`` redacted and kept unique in its object; a redacted key marks the object."""
        redacted, count = self.pattern.subn(MARKER, key)
        if count:
            self.hits.append(path)
        name, n = redacted, 1
        while name in taken:
            n += 1
            name = f"{redacted}#{n}"
        return name

    def block(self, block: JsonObject, path: Path) -> JsonObject:
        """A content block; a text block's ``text`` was already handled by the run scan."""
        skip = "text" if _is_text_block(block) else None
        return {k: v if k == skip else self.value(v, (*path, k)) for k, v in block.items()}

    def _string(self, value: str, path: Path) -> str:
        redacted, count = self.pattern.subn(MARKER, value)
        if count:
            self.hits.append(path)
        return redacted
