"""Redaction of known secret values from tool results.

Responsibility: compile the known secret values into one pattern at startup
and replace every occurrence in a result with a fixed marker, reporting the
JSONPath of each node that held one so the gateway can label it ``secret``
(invariant I9). Runs of adjacent text content blocks are scanned as one
string, so a value split across block boundaries is found. It must never log,
return or raise with a secret value, and must not decide labels itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from mcp_relay.types import JsonObject, JsonValue, ToolResult

from provgate.jsonpath import Path

MARKER = "[REDACTED]"


@dataclass(frozen=True, slots=True)
class Redaction:
    """A redacted result and the paths (in the result's wire shape) that held a secret."""

    result: ToolResult
    paths: tuple[Path, ...]


class Redactor:
    """Finds and replaces known values. Holds one compiled pattern, built once."""

    __slots__ = ("_pattern",)

    def __init__(self, values: Iterable[str]) -> None:
        unique = sorted({v for v in values if v}, key=lambda v: (-len(v), v))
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
    """Redact each maximal run of adjacent text blocks as one concatenated string."""
    out = list(blocks)
    start = 0
    while start < len(out):
        if not _is_text_block(out[start]):
            start += 1
            continue
        end = start
        while end < len(out) and _is_text_block(out[end]):
            end += 1
        _redact_run(pattern, out, range(start, end), hits)
        start = end
    return out


def _redact_run(
    pattern: re.Pattern[str], blocks: list[JsonObject], indices: range, hits: list[Path]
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
        return {k: self.value(v, (*path, k)) for k, v in value.items()}

    def block(self, block: JsonObject, path: Path) -> JsonObject:
        """A content block; a text block's ``text`` was already handled by the run scan."""
        skip = "text" if _is_text_block(block) else None
        return {k: v if k == skip else self.value(v, (*path, k)) for k, v in block.items()}

    def _string(self, value: str, path: Path) -> str:
        redacted, count = self.pattern.subn(MARKER, value)
        if count:
            self.hits.append(path)
        return redacted
