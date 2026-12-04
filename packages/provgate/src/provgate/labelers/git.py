"""Labeler for git tools.

Responsibility: label repository metadata ``trusted_tool`` and everything an
author controls ``untrusted``. Object ids (``sha``, ``hash``, ``oid``,
``parents``, ``tree``) are derived from content by git and cannot be chosen
as free text, so those fields in ``structuredContent`` are ``trusted_tool``;
file contents, commit messages, author names, dates, branch and file names
are author-controlled and stay ``untrusted`` (the whole result's label).
Tools listed in ``metadata_tools`` are labelled ``trusted_tool`` as a whole.
Confidentiality and readers come from the tool spec's ``result``. It must
not run git or read the repository.
"""

from __future__ import annotations

from collections.abc import Iterable

from mcp_relay.types import JsonValue, ToolCall, ToolResult

from provgate.config import ToolSpec
from provgate.jsonpath import Path
from provgate.labelers.base import label_map
from provgate.labelmap import LabelMap
from provgate.labels import Integrity, Label

DEFAULT_METADATA_FIELDS = ("sha", "hash", "oid", "parents", "tree")


class GitLabeler:
    __slots__ = ("_fields", "_tools")

    def __init__(
        self,
        metadata_fields: Iterable[str] = DEFAULT_METADATA_FIELDS,
        metadata_tools: Iterable[str] = (),
    ) -> None:
        self._fields = frozenset(metadata_fields)
        self._tools = frozenset(metadata_tools)

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap:
        base = spec.result.to_label()
        trusted = Label(Integrity.TRUSTED_TOOL, base.confidentiality, base.readers)
        untrusted = Label(Integrity.UNTRUSTED, base.confidentiality, base.readers)
        if call.tool in self._tools:
            return LabelMap.whole(trusted)
        found: list[Path] = []
        if result.structured_content is not None:
            self._collect(result.structured_content, ("structuredContent",), found)
        return label_map(untrusted, dict.fromkeys(found, trusted))

    def _collect(self, value: JsonValue, path: Path, found: list[Path]) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key in self._fields:
                    found.append((*path, key))
                else:
                    self._collect(child, (*path, key), found)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                self._collect(child, (*path, index), found)
