"""Traffic tap and replay: record tool traffic as JSON Lines and serve it back.

Responsibility: ``TapInterceptor`` writes one deterministic JSON line (sorted
keys, compact separators) per tool list and per tool call with its result, or
the exception class name when the call raised; request ids, context ids and
request ``_meta`` are left out so two runs of the same traffic produce the
same file. ``ReplayUpstream`` serves those results back keyed by the
canonical ``(tool, arguments)`` pair (the latest recording of a pair wins) and
raises ``ReplayMissError`` for anything not recorded. It must not touch the
network, and it must not be pointed at files containing secrets (results are
recorded verbatim).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Protocol, TextIO, cast

from mcp_relay.errors import ReplayMissError
from mcp_relay.interceptor import CallNext
from mcp_relay.types import JsonObject, JsonValue, ToolCall, ToolDef, ToolResult
from mcp_relay.upstream import UpstreamIdentity

MAX_REPLAY_BYTES: Final = 256 * 1024 * 1024
KIND_CALL: Final = "call"
KIND_LIST: Final = "list_tools"


def canonical(value: JsonValue) -> str:
    """Stable JSON: sorted keys, no whitespace, non-ASCII kept."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def call_key(tool: str, arguments: JsonObject) -> str:
    """The replay key of a call."""
    return canonical([tool, arguments])


class LineSink(Protocol):
    def write_line(self, line: str) -> None: ...


class FileLineSink:
    """Appends lines to a text stream and flushes after each."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write_line(self, line: str) -> None:
        self._stream.write(line + "\n")
        self._stream.flush()


class TapInterceptor:
    """Records calls, results and tool lists; changes nothing."""

    def __init__(self, sink: LineSink) -> None:
        self._sink = sink

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        record: JsonObject = {
            "kind": KIND_CALL,
            "server_id": call.server_id,
            "tool": call.tool,
            "arguments": call.arguments,
        }
        try:
            result = await call_next(call)
        except Exception as exc:
            self._sink.write_line(canonical({**record, "error": type(exc).__name__}))
            raise
        self._sink.write_line(canonical({**record, "result": result.to_wire()}))
        return result

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        wire: list[JsonValue] = [tool.to_wire() for tool in tools]
        self._sink.write_line(canonical({"kind": KIND_LIST, "server_id": server_id, "tools": wire}))
        return list(tools)


def _tool_from_wire(data: JsonObject) -> ToolDef:
    output = data.get("outputSchema")
    annotations = data.get("annotations")
    schema = data.get("inputSchema")
    return ToolDef(
        name=str(data["name"]),
        description=str(data.get("description", "")),
        input_schema=schema if isinstance(schema, dict) else {"type": "object"},
        output_schema=output if isinstance(output, dict) else None,
        annotations=annotations if isinstance(annotations, dict) else None,
    )


class ReplayUpstream:
    """An upstream that answers from a tap recording of server ``server_id``."""

    def __init__(self, server_id: str, path: Path | str) -> None:
        self.server_id = server_id
        self._path = Path(path)
        self._results: dict[str, ToolResult] = {}
        self._tools: list[ToolDef] | None = None
        self._load()

    def _load(self) -> None:
        if self._path.stat().st_size > MAX_REPLAY_BYTES:
            raise ReplayMissError(self.server_id, "recording too large")
        with self._path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    self._absorb(cast(JsonObject, json.loads(line)))

    def _absorb(self, record: JsonObject) -> None:
        if record.get("server_id") != self.server_id:
            return
        if record.get("kind") == KIND_LIST and isinstance(record.get("tools"), list):
            tools = cast(list[JsonObject], record["tools"])
            self._tools = [_tool_from_wire(tool) for tool in tools]
        result = record.get("result")
        if record.get("kind") == KIND_CALL and isinstance(result, dict):
            arguments = record.get("arguments")
            key = call_key(str(record["tool"]), arguments if isinstance(arguments, dict) else {})
            self._results[key] = ToolResult.from_wire(result)

    def identity(self) -> UpstreamIdentity:
        return UpstreamIdentity(kind="memory", argv=("replay", str(self._path)))

    async def list_tools(self) -> list[ToolDef]:
        """The latest recorded list, or one bare tool per recorded tool name."""
        if self._tools is not None:
            return list(self._tools)
        names = sorted({json.loads(key)[0] for key in self._results})
        return [
            ToolDef(name=name, description="", input_schema={"type": "object"}) for name in names
        ]

    async def call_tool(self, name: str, arguments: JsonObject, meta: JsonObject) -> ToolResult:
        try:
            return self._results[call_key(name, arguments)]
        except KeyError:
            raise ReplayMissError(self.server_id, "no recording") from None

    async def aclose(self) -> None:
        return None
