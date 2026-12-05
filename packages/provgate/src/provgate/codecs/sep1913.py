"""Reader for SEP-1913 trust and sensitivity annotations (experimental, read only).

SEP-1913 is an open draft MCP proposal for per-item annotations:
``sensitiveHint`` (``low`` | ``medium`` | ``high``), ``privateHint``,
``openWorldHint``, ``maliciousActivityHint`` (booleans) and ``attribution``.
We read them from each content block's ``annotations`` (path
``$['content'][i]``) and from a result-level ``_meta["annotations"]`` object
(path ``$``). When the result has ``structuredContent`` (the same data in
JSON form, which the mode A runtime reads), the hints of every block are
joined into ``$`` as well, so they cover that view too. They are hints and
only ever restrict:

- ``openWorldHint`` or ``maliciousActivityHint`` true: integrity ``untrusted``;
- ``sensitiveHint`` ``medium``: at least ``user``; ``high``: ``secret``;
- ``privateHint`` true: at least ``user``;
- ``attribution`` and any other key: ignored.

Because a hint cannot raise integrity or widen readers, the reader is never
authoritative, even for a server with ``trust_labels``. It has no encoder:
the draft may change, and we do not emit a format we might have to retract.
This module must not decide whether decoded labels are trusted.
"""

from __future__ import annotations

from mcp_relay.types import JsonObject, JsonValue, ToolResult

from provgate.codecs.base import CodecError
from provgate.jsonpath import Path, format_path
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, Confidentiality, Integrity, Label

META_KEY = "annotations"
_SENSITIVITY = {
    "low": Confidentiality.PUBLIC,
    "medium": Confidentiality.USER,
    "high": Confidentiality.SECRET,
}
_FLAGS = ("privateHint", "openWorldHint", "maliciousActivityHint")


class Sep1913Reader:
    name = "sep-1913"
    experimental = True

    def read(self, result: ToolResult) -> LabelMap | None:
        """Hints as a label map, or None when the result carries none. Raises CodecError."""
        entries: dict[Path, Label] = {}
        meta_hints = result.meta.get(META_KEY)
        if meta_hints is not None:
            entries[()] = hint_label(meta_hints)
        for index, block in enumerate(result.content):
            annotations = block.get("annotations")
            if annotations is not None and _has_hints(annotations):
                entries[("content", index)] = hint_label(annotations)
        if not entries:
            return None
        if result.structured_content is not None:
            entries[()] = Label.join_all(entries.values())
        entries.setdefault((), BOTTOM)
        return LabelMap(
            tuple(sorted(entries.items(), key=lambda kv: (len(kv[0]), format_path(kv[0]))))
        )


def _has_hints(annotations: JsonValue) -> bool:
    if not isinstance(annotations, dict):
        return True  # malformed: hint_label raises
    return any(key in annotations for key in ("sensitiveHint", *_FLAGS))


def hint_label(annotations: JsonValue) -> Label:
    """The restriction one annotations object stands for. Raises CodecError."""
    if not isinstance(annotations, dict):
        raise CodecError("annotations must be an object")
    flags = {name: _flag(annotations, name) for name in _FLAGS}
    integrity = Integrity.TRUSTED_USER
    if flags["openWorldHint"] or flags["maliciousActivityHint"]:
        integrity = Integrity.UNTRUSTED
    level = _sensitivity(annotations.get("sensitiveHint"))
    if flags["privateHint"]:
        level = max(level, Confidentiality.USER)
    return Label(integrity, level)


def _flag(annotations: JsonObject, name: str) -> bool:
    value = annotations.get(name)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise CodecError("hint flags must be booleans")
    return value


def _sensitivity(value: JsonValue) -> Confidentiality:
    if value is None:
        return Confidentiality.PUBLIC
    if not isinstance(value, str) or value not in _SENSITIVITY:
        raise CodecError("sensitiveHint must be low, medium or high")
    return _SENSITIVITY[value]
