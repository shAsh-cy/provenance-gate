"""HTTP hardening for the gateway's localhost endpoint (threat T9).

Responsibility: pure ASGI middleware, mounted outermost to innermost in this
order on the relay's Starlette app:

1. ``HostOriginGuard``: ``Host`` must be in the allow-list (DNS rebinding) and
   ``Origin``, when sent, must be a configured origin.
2. ``Cors``: answers preflight for configured origins (``Authorization``
   allowed) and adds ``Access-Control-Allow-Origin`` to their responses.
3. ``BearerAuth``: a valid bearer token of the right scope (``operator`` for
   the operator routes, ``mcp`` for everything else); the verified client is
   put in ``scope["state"]`` for the context resolver.
4. ``BodyLimits``: request body size and JSON nesting depth.

Rejections carry a fixed JSON body ``{"error": code}``. This module must not
echo request content in a response and must not log tokens.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from typing import Protocol

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from provgate.gateway.tokens import Client

DEFAULT_ORIGINS = ("http://localhost:4317", "http://127.0.0.1:4317")
OPERATOR_PREFIXES = ("/events", "/approvals", "/contexts")
STATE_CLIENT = "provgate_client"
ALLOW_HEADERS = "authorization, content-type, last-event-id, mcp-protocol-version, mcp-session-id"
ALLOW_METHODS = "GET, POST, DELETE, OPTIONS"
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_STRINGS = re.compile(rb'"(?:[^"\\]|\\.)*"', re.DOTALL)
_BRACKETS = re.compile(rb"[\[\]{}]")


class TokenVerifier(Protocol):
    def verify(self, token: str) -> Client | None: ...


def allowed_hosts(host: str, port: int) -> frozenset[str]:
    """``Host`` header values accepted for a server bound to ``host:port``."""
    names = {host, "127.0.0.1", "localhost", "[::1]"}
    return frozenset(f"{name}:{port}".lower() for name in names)


def client_from_scope(scope: Scope) -> Client | None:
    state = scope.get("state")
    found = state.get(STATE_CLIENT) if isinstance(state, dict) else None
    return found if isinstance(found, Client) else None


def context_id_from_scope(scope: Scope) -> str:
    """Mode B context for an HTTP request: the authenticated client (ADR 0008)."""
    client = client_from_scope(scope)
    if client is None:
        raise LookupError("request was not authenticated")
    return client.context_id


async def reject(
    send: Send, status: int, code: str, headers: Sequence[tuple[str, str]] = ()
) -> None:
    body = json.dumps({"error": code}).encode()
    raw = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    raw.extend((k.encode("latin-1"), v.encode("latin-1")) for k, v in headers)
    await send({"type": "http.response.start", "status": status, "headers": raw})
    await send({"type": "http.response.body", "body": body})


class HostOriginGuard:
    __slots__ = ("_app", "_hosts", "_origins")

    def __init__(self, app: ASGIApp, hosts: Iterable[str], origins: Iterable[str]) -> None:
        self._app = app
        self._hosts = frozenset(h.lower() for h in hosts)
        self._origins = frozenset(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = Headers(scope=scope)
            if headers.get("host", "").lower() not in self._hosts:
                await reject(send, 403, "forbidden_host")
                return
            origin = headers.get("origin")
            if origin is not None and origin not in self._origins:
                await reject(send, 403, "forbidden_origin")
                return
        await self._app(scope, receive, send)


class Cors:
    __slots__ = ("_app", "_origins")

    def __init__(self, app: ASGIApp, origins: Iterable[str]) -> None:
        self._app = app
        self._origins = frozenset(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        origin = Headers(scope=scope).get("origin") if scope["type"] == "http" else None
        if origin is None or origin not in self._origins:
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if scope["method"] == "OPTIONS" and "access-control-request-method" in headers:
            await self._preflight(origin, send)
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message.get("headers", []),
                    (b"access-control-allow-origin", origin.encode("latin-1")),
                    (b"vary", b"Origin"),
                ]
            await send(message)

        await self._app(scope, receive, send_with_cors)

    @staticmethod
    async def _preflight(origin: str, send: Send) -> None:
        headers = [
            (b"access-control-allow-origin", origin.encode("latin-1")),
            (b"access-control-allow-methods", ALLOW_METHODS.encode()),
            (b"access-control-allow-headers", ALLOW_HEADERS.encode()),
            (b"access-control-max-age", b"600"),
            (b"vary", b"Origin"),
            (b"content-length", b"0"),
        ]
        await send({"type": "http.response.start", "status": 204, "headers": headers})
        await send({"type": "http.response.body", "body": b""})


class BearerAuth:
    __slots__ = ("_app", "_operator", "_tokens")

    def __init__(
        self,
        app: ASGIApp,
        tokens: TokenVerifier,
        operator_prefixes: Sequence[str] = OPERATOR_PREFIXES,
    ) -> None:
        self._app = app
        self._tokens = tokens
        self._operator = tuple(operator_prefixes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        client = self._client(Headers(scope=scope).get("authorization", ""))
        if client is None:
            await reject(send, 401, "unauthorized", [("www-authenticate", "Bearer")])
            return
        path: str = scope["path"]
        needed = "operator" if path.startswith(self._operator) else "mcp"
        if client.scope != needed:
            await reject(send, 403, "wrong_token_scope")
            return
        state = scope.setdefault("state", {})
        state[STATE_CLIENT] = client
        await self._app(scope, receive, send)

    def _client(self, header: str) -> Client | None:
        kind, _, token = header.partition(" ")
        if kind.lower() != "bearer" or not token.strip():
            return None
        return self._tokens.verify(token.strip())


def json_too_deep(body: bytes, limit: int) -> bool:
    """True when arrays and objects nest deeper than ``limit`` (strings ignored)."""
    depth = 0
    for match in _BRACKETS.finditer(_STRINGS.sub(b'""', body)):
        if match.group() in (b"[", b"{"):
            depth += 1
            if depth > limit:
                return True
        else:
            depth -= 1
    return False


class BodyLimits:
    __slots__ = ("_app", "_max_body", "_max_depth")

    def __init__(self, app: ASGIApp, max_body: int, max_depth: int) -> None:
        self._app = app
        self._max_body = max_body
        self._max_depth = max_depth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in _BODY_METHODS:
            await self._app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self._max_body):
            await reject(send, 413, "request_too_large")
            return
        body = await self._read(receive)
        if body is None:
            await reject(send, 413, "request_too_large")
            return
        if json_too_deep(body, self._max_depth):
            await reject(send, 400, "json_too_deep")
            return
        await self._app(scope, _replay(body, receive), send)

    async def _read(self, receive: Receive) -> bytes | None:
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return b"".join(chunks)
            chunk: bytes = message.get("body", b"")
            total += len(chunk)
            if total > self._max_body:
                return None
            chunks.append(chunk)
            if not message.get("more_body", False):
                return b"".join(chunks)


def _replay(body: bytes, receive: Receive) -> Receive:
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay
