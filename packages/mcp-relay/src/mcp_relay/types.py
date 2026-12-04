"""Plain data types that cross the relay: tool definitions, calls and results.

Responsibility: a transport-independent, JSON-shaped view of MCP tool traffic.
Results keep the MCP wire shape (``content``, ``structuredContent``,
``isError``, ``_meta``) so JSONPath label keys address the same nodes a client
sees. These types must not carry any information-flow concept.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
type JsonObject = dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class ToolDef:
    """One tool as an upstream server describes it."""

    name: str
    description: str
    input_schema: JsonObject
    output_schema: JsonObject | None = None
    annotations: JsonObject | None = None

    def to_wire(self) -> JsonObject:
        out: JsonObject = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }
        if self.output_schema is not None:
            out["outputSchema"] = self.output_schema
        if self.annotations is not None:
            out["annotations"] = self.annotations
        return out


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A downstream request to call ``tool`` on upstream ``server_id``.

    ``context_id`` identifies the client context (ADR 0008). ``meta`` is the
    request ``_meta`` object as sent by the client.
    """

    server_id: str
    tool: str
    arguments: JsonObject
    context_id: str
    request_id: str
    meta: JsonObject = field(default_factory=dict)

    def with_arguments(self, arguments: JsonObject) -> ToolCall:
        return replace(self, arguments=arguments)


@dataclass(frozen=True, slots=True)
class ToolResult:
    """A tool result in MCP wire shape."""

    content: list[JsonObject]
    structured_content: JsonObject | None = None
    is_error: bool = False
    meta: JsonObject = field(default_factory=dict)

    def to_wire(self) -> JsonObject:
        """The result as a JSON object; JSONPath label keys are rooted here."""
        out: JsonObject = {"content": list(self.content), "isError": self.is_error}
        if self.structured_content is not None:
            out["structuredContent"] = self.structured_content
        if self.meta:
            out["_meta"] = self.meta
        return out

    @staticmethod
    def from_wire(data: JsonObject) -> ToolResult:
        content = data.get("content")
        structured = data.get("structuredContent")
        meta = data.get("_meta")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        return ToolResult(
            content=blocks,
            structured_content=structured if isinstance(structured, dict) else None,
            is_error=data.get("isError") is True,
            meta=dict(meta) if isinstance(meta, dict) else {},
        )

    def with_meta(self, extra: JsonObject) -> ToolResult:
        return replace(self, meta={**self.meta, **extra})

    @staticmethod
    def error(code: str, message: str, meta: JsonObject | None = None) -> ToolResult:
        """An error result with a fixed code. ``message`` must not echo untrusted data."""
        return ToolResult(
            content=[{"type": "text", "text": f"{code}: {message}"}],
            is_error=True,
            meta=meta or {},
        )
