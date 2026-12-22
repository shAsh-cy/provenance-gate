"""Operator routes on the gateway's HTTP app.

Responsibility: Starlette routes for the operator (token scope ``operator``,
enforced by ``BearerAuth``):

- ``GET /events``: server-sent events, loopback peers only. ``hello`` on
  connect (gateway version, schema version 1, mode, servers), then every bus
  event, and a ``heartbeat`` after each quiet interval (15 s by default).
  ``hello`` and ``heartbeat`` carry the latest bus ``seq`` without advancing
  it, so a gap between two data events' ``seq`` means dropped events.
- ``GET /approvals``: pending approvals, none past its time, arguments and flow reasons redacted
  of secrets.
- ``POST /approvals/{id}/approve`` and ``POST /approvals/{id}/deny``.
- ``POST /contexts/{id}/reset``: clear one mode B context.

Responses are fixed shapes; errors are ``{"error": code}``. It must not
decide or approve anything on its own, and must not accept a token in a URL.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from mcp_relay.types import JsonObject, JsonValue
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import BaseRoute, Route

from provgate.errors import ProvgateError
from provgate.gateway.contexts import ContextStore
from provgate.gateway.events import (
    CLOSED,
    SCHEMA_VERSION,
    EventBus,
    Subscription,
    TooManySubscribersError,
)
from provgate.gateway.expiry import ExpiryWatch
from provgate.gateway.http_guard import client_from_scope
from provgate.gateway.recorder import Recorder, argument_fields, flow_json
from provgate.ports import ApprovalBroker, ApprovalRequest
from provgate.secrets.redactor import Redactor

LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1"})
HEARTBEAT_SECONDS = 15.0


@dataclass(frozen=True, slots=True)
class HelloInfo:
    gateway_version: str
    mode: str
    servers: tuple[str, ...]


class ContextControl:
    """Resets one mode B context and records that it did."""

    __slots__ = ("_recorder", "_store")

    def __init__(self, store: ContextStore, recorder: Recorder) -> None:
        self._store = store
        self._recorder = recorder

    def reset(self, context_id: str) -> bool:
        existed = self._store.reset(context_id)
        self._recorder.context_reset(context_id)
        return existed

    def context_ids(self) -> list[str]:
        return self._store.context_ids()


def approval_json(request: ApprovalRequest, redactor: Redactor) -> JsonObject:
    return {
        "approval_id": request.approval_id,
        "call_hash": request.call_hash,
        "context_id": request.context_id,
        "server": request.server_id,
        "tool": request.tool,
        "arguments": redactor.redact_json(request.arguments),
        "rule": request.decision.rule,
        "path": flow_json(request.decision.path, redactor),
        **argument_fields(request.decision, redactor),
        "created_at": request.created_at,
        "expires_at": request.expires_at,
        "status": request.status,
        "batched": request.batched,
    }


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def sse_line(event: JsonObject) -> str:
    return "data: " + json.dumps(event, separators=(",", ":"), sort_keys=True) + "\n\n"


class OperatorApi:
    __slots__ = (
        "_approvals",
        "_bus",
        "_contexts",
        "_expiry",
        "_heartbeat",
        "_hello",
        "_peers",
        "_recorder",
        "_redactor",
    )

    def __init__(
        self,
        *,
        bus: EventBus,
        approvals: ApprovalBroker,
        expiry: ExpiryWatch,
        contexts: ContextControl,
        recorder: Recorder,
        redactor: Redactor,
        hello: HelloInfo,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
        local_peers: frozenset[str] = LOOPBACK_PEERS,
    ) -> None:
        self._bus = bus
        self._approvals = approvals
        self._expiry = expiry
        self._contexts = contexts
        self._recorder = recorder
        self._redactor = redactor
        self._hello = hello
        self._heartbeat = heartbeat_seconds
        self._peers = local_peers

    def routes(self) -> list[BaseRoute]:
        return [
            Route("/events", self.events, methods=["GET"]),
            Route("/approvals", self.list_approvals, methods=["GET"]),
            Route("/approvals/{approval_id}/approve", self.approve, methods=["POST"]),
            Route("/approvals/{approval_id}/deny", self.deny, methods=["POST"]),
            Route("/contexts/{context_id}/reset", self.reset_context, methods=["POST"]),
        ]

    async def events(self, request: Request) -> Response:
        if request.client is None or request.client.host not in self._peers:
            return _error(403, "not_local")
        try:
            subscription = self._bus.subscribe()
        except TooManySubscribersError:
            return _error(503, "too_many_subscribers")
        return StreamingResponse(
            self.stream(subscription),
            media_type="text/event-stream",
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    async def stream(self, subscription: Subscription) -> AsyncIterator[str]:
        """``hello``, then bus events and heartbeats until the bus closes."""
        try:
            yield sse_line(self._bus.peek("hello", self._hello_fields()))
            while True:
                item = await subscription.next(self._heartbeat)
                if item is CLOSED:
                    return
                yield sse_line(item if item is not None else self._bus.peek("heartbeat", {}))
        finally:
            self._bus.unsubscribe(subscription)

    def _hello_fields(self) -> JsonObject:
        servers: list[JsonValue] = list(self._hello.servers)
        return {
            "gateway_version": self._hello.gateway_version,
            "schema_version": SCHEMA_VERSION,
            "mode": self._hello.mode,
            "servers": servers,
        }

    async def list_approvals(self, request: Request) -> Response:
        self._expiry.announce()
        items: list[JsonValue] = [
            approval_json(r, self._redactor) for r in self._approvals.pending()
        ]
        return JSONResponse({"approvals": items})

    async def approve(self, request: Request) -> Response:
        return self._resolve(request, self._approvals.approve)

    async def deny(self, request: Request) -> Response:
        return self._resolve(request, self._approvals.deny)

    def _resolve(self, request: Request, action: Callable[[str], ApprovalRequest]) -> Response:
        approval_id = str(request.path_params["approval_id"])
        self._expiry.announce()  # an answer that comes too late follows the expiry
        try:
            resolved = action(approval_id)
        except LookupError:
            return _error(404, "unknown_approval")
        except ProvgateError as exc:
            return _error(409, exc.code.value)
        except ValueError:
            return _error(409, "approval_not_pending")
        operator = client_from_scope(request.scope)
        by = "client:unknown" if operator is None else operator.context_id
        self._recorder.approval_resolved(approval_id, resolved.status, resolved.call_hash, by)
        return JSONResponse(approval_json(resolved, self._redactor))

    async def reset_context(self, request: Request) -> Response:
        context_id = str(request.path_params["context_id"])
        existed = self._contexts.reset(context_id)
        return JSONResponse({"context_id": context_id, "existed": existed})
