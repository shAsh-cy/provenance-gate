"""An MCP server over raw sockets that misbehaves on request, for the failure tests.

The name of the called tool says what goes wrong with its answer. ``modern``
servers answer ``server/discover``; the others need the handshake and a
session. ``calls`` holds every tools/call received, so a test can prove that
no call arrived twice.
"""

from __future__ import annotations

import asyncio
import gzip
import json
from contextlib import suppress

JSON = "application/json"
SSE = "text/event-stream"
TOOLS = (
    "ok",
    "reset",
    "garbage",
    "not_json",
    "deep_json",
    "html",
    "status",
    "half",
    "half_sse",
    "wrong_id",
    "hang",
    "stall_body",
    "huge",
    "huge_sse",
    "gzip",
    "accepted",
    "redirect",
    "drip",
)
CHUNK = b"x" * 65536


def _head(status: int, media: str, *extra: str) -> bytes:
    lines = [f"HTTP/1.1 {status} X", f"content-type: {media}", *extra, "", ""]
    return "\r\n".join(lines).encode()


def _answer(request_id: object, result: dict[str, object] | None) -> bytes:
    answer: dict[str, object] = {"jsonrpc": "2.0", "id": request_id}
    if result is None:
        answer["error"] = {"code": -32601, "message": "no"}
    else:
        answer["result"] = {"resultType": "complete", **result}
    return json.dumps(answer).encode()


class FaultyServer:
    def __init__(self, port: int, *, modern: bool, huge_bytes: int = 0) -> None:
        self.port = port
        self.modern = modern
        self.huge_bytes = huge_bytes
        self.calls: list[str] = []
        self.handshakes = 0
        self.sent = 0
        self.tools = list(TOOLS)
        self.started = asyncio.Event()
        """Set when a tools/call has arrived."""
        self.hung_up = asyncio.Event()
        """Set when the client closed the connection of a ``drip`` call."""
        self._session = 0
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    async def start(self) -> None:
        self._session += 1
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)

    async def stop(self) -> None:
        """Die: stop listening and reset every connection."""
        assert self._server is not None
        self._server.close()
        for writer in tuple(self._writers):
            writer.transport.abort()
        with suppress(TimeoutError):
            await asyncio.wait_for(self._server.wait_closed(), 5)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
                fields = dict(
                    line.split(": ", 1) for line in head.split("\r\n")[1:] if ": " in line
                )
                body = await reader.readexactly(int(fields.get("content-length", 0)))
                if not await self._answer(head, fields, body, writer):
                    return
        except (OSError, asyncio.IncompleteReadError):
            return
        finally:
            self._writers.discard(writer)
            writer.close()

    async def _answer(
        self, head: str, fields: dict[str, str], body: bytes, writer: asyncio.StreamWriter
    ) -> bool:
        if not head.startswith("post"):
            await self._plain(writer, 405, b"")
            return True
        message = json.loads(body)
        method, request_id = message["method"], message.get("id")
        session = fields.get("mcp-session-id")
        if session is not None and session != str(self._session):
            await self._plain(writer, 404, b"")
            return True
        if request_id is None:
            await self._plain(writer, 202, b"")
            return True
        if method == "tools/call":
            return await self._call(message["params"]["name"], request_id, writer)
        await self._reply(writer, request_id, self._result(method))
        return True

    def _result(self, method: str) -> dict[str, object] | None:
        info = {"capabilities": {"tools": {}}, "serverInfo": {"name": "f", "version": "1"}}
        if method == "server/discover" and self.modern:
            versions = ["2026-07-28"]
            return {"supportedVersions": versions, "ttlMs": 0, "cacheScope": "private", **info}
        if method == "initialize":
            self.handshakes += 1
            return {"protocolVersion": "2025-06-18", **info}
        if method == "tools/list":
            tools = [{"name": n, "inputSchema": {"type": "object"}} for n in self.tools]
            return {"tools": tools, "ttlMs": 0, "cacheScope": "private"}
        return None

    async def _reply(
        self, writer: asyncio.StreamWriter, request_id: object, result: dict[str, object] | None
    ) -> None:
        await self._plain(writer, 200, _answer(request_id, result))

    async def _plain(self, writer: asyncio.StreamWriter, status: int, body: bytes) -> None:
        extra = [f"content-length: {len(body)}", f"mcp-session-id: {self._session}"]
        if self.modern:
            extra.pop()
        writer.write(_head(status, JSON, *extra) + body)
        await writer.drain()

    async def _call(self, tool: str, request_id: object, writer: asyncio.StreamWriter) -> bool:
        self.calls.append(tool)
        self.started.set()
        fine: dict[str, object] = {"content": [{"type": "text", "text": "fine"}]}
        packed = gzip.compress(_answer(request_id, fine))
        simple = {
            "garbage": b"\x00\xff not http at all\r\n\r\n",
            "not_json": _head(200, JSON, "content-length: 6") + b"{oops}",
            "deep_json": _head(200, JSON, "content-length: 200000") + b"[" * 200000,
            "html": _head(200, "text/html", "content-length: 2") + b"hi",
            "status": _head(500, "text/plain", "content-length: 6") + b"secret",
            "half": _head(200, JSON, "content-length: 900") + b'{"jsonrpc":',
            "half_sse": _head(200, SSE) + b"event: message\ndata: {",
            "stall_body": _head(200, JSON, "content-length: 900") + b'{"jsonrpc":',
            "gzip": _head(200, JSON, f"content-length: {len(packed)}", "content-encoding: gzip")
            + packed,
            "accepted": _head(202, JSON, "content-length: 0"),
            "redirect": _head(302, JSON, "content-length: 0", "location: http://evil.example/"),
        }
        if tool == "ok":
            await self._reply(writer, request_id, fine)
            return True
        if tool == "wrong_id":
            await self._reply(writer, "someone-else", {"content": []})
            return True
        if tool == "reset":
            writer.transport.abort()
            return False
        if tool == "drip":
            writer.write(_head(200, JSON, "content-length: 1000000") + b"[")
            while not writer.is_closing():
                writer.write(b" ")
                await asyncio.sleep(0.01)
            self.hung_up.set()
            return False
        if tool.startswith("huge"):
            await self._huge(tool, writer)
            return False
        writer.write(simple.get(tool, b""))
        await writer.drain()
        if tool in ("hang", "stall_body"):
            await asyncio.sleep(3600)
        return tool in ("not_json", "html", "status", "accepted", "redirect")

    async def _huge(self, tool: str, writer: asyncio.StreamWriter) -> None:
        self.sent = 0
        writer.write(_head(200, SSE if tool == "huge_sse" else JSON, "connection: close"))
        writer.write(b'data: {"x":"' if tool == "huge_sse" else b'{"x":"')
        while self.sent < self.huge_bytes:
            writer.write(CHUNK)
            self.sent += len(CHUNK)
            await writer.drain()
