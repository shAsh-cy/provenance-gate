"""RFC 9535 singular JSONPath queries in normalized form.

Responsibility: parse, format and evaluate the singular queries used as keys of
label maps (``$``, ``$['name']``, ``$[0]``, and the shorthand ``$.name``), and
answer prefix questions between them. Paths are compiled once and cached as
tuples of segments. It must not support wildcards, slices, filters or
descendant segments: label keys address exactly one node.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from functools import lru_cache

from provgate.canonical import JsonValue

type Segment = str | int
type Path = tuple[Segment, ...]

ROOT: Path = ()
_TOKEN = re.compile(
    r"""\[\s*'((?:[^'\\]|\\.)*)'\s*\]"""  # ['name']
    r"""|\[\s*"((?:[^"\\]|\\.)*)"\s*\]"""  # ["name"]
    r"|\[\s*(0|-?[1-9][0-9]*)\s*\]"  # [0]
    r"|\.([A-Za-z_][A-Za-z0-9_]*)"  # .name
)
_ESCAPES = {
    "\\'": "'",
    '\\"': '"',
    "\\\\": "\\",
    "\\b": "\b",
    "\\f": "\f",
    "\\n": "\n",
    "\\r": "\r",
    "\\t": "\t",
    "\\/": "/",
}
_ESCAPE_RE = re.compile(r"\\(?:u[0-9a-fA-F]{4}|.)")


class JsonPathError(ValueError):
    """A string is not a singular RFC 9535 query."""


def _unescape(raw: str) -> str:
    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith("\\u"):
            return chr(int(token[2:], 16))
        if token not in _ESCAPES:
            raise JsonPathError("invalid escape")
        return _ESCAPES[token]

    return _ESCAPE_RE.sub(repl, raw)


@lru_cache(maxsize=4096)
def parse(text: str) -> Path:
    """Parse a singular query into segments. Raises JsonPathError."""
    if not text.startswith("$"):
        raise JsonPathError("query must start with $")
    segments: list[Segment] = []
    pos = 1
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None:
            raise JsonPathError(f"not a singular query at offset {pos}")
        single, double, index, dotted = match.groups()
        if index is not None:
            segments.append(int(index))
        elif dotted is not None:
            segments.append(dotted)
        else:
            segments.append(_unescape(single if single is not None else double))
        pos = match.end()
    return tuple(segments)


def _quote(name: str) -> str:
    out = []
    for ch in name:
        if ch in ("'", "\\"):
            out.append("\\" + ch)
        elif ord(ch) < 0x20:
            out.append(
                {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}.get(
                    ch, f"\\u{ord(ch):04x}"
                )
            )
        else:
            out.append(ch)
    return "'" + "".join(out) + "'"


def format_path(path: Sequence[Segment]) -> str:
    """Normalized path string per RFC 9535 section 2.7."""
    parts = ["$"]
    for seg in path:
        parts.append(f"[{seg}]" if isinstance(seg, int) else f"[{_quote(seg)}]")
    return "".join(parts)


def normalize(text: str) -> str:
    return format_path(parse(text))


def is_prefix(prefix: Path, path: Path) -> bool:
    return len(prefix) <= len(path) and path[: len(prefix)] == prefix


def get(document: JsonValue, path: Path) -> JsonValue:
    """Value at ``path``. Raises KeyError when the node does not exist."""
    node = document
    for seg in path:
        if isinstance(seg, int):
            if not isinstance(node, list) or isinstance(seg, bool):
                raise KeyError(seg)
            node = node[seg]
        else:
            if not isinstance(node, dict):
                raise KeyError(seg)
            node = node[seg]
    return node
