"""The console's HTTP routes.

Responsibility: the login link, the API of ADR 0078 and the built web app, on
top of the login gate, the hub and the gateway client. A decision on an
approval needs the session, the console's own origin and the CSRF token, and
is made by the gateway. Errors are ``{"error": code}`` with a code from
``schemas/console.schema.json``. It must not put the operator token, or an
error text from elsewhere, in a response.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from provgate_console import __version__
from provgate_console.contract import JsonObject, dump
from provgate_console.errors import (
    ApiError,
    ApprovalNotPendingError,
    GatewayError,
    TokenRejectedError,
    UnknownApprovalError,
)
from provgate_console.follower import Follower
from provgate_console.gateway import GatewayClient, Resolution
from provgate_console.guard import Guard, names_own_origin, own_hosts, refusal
from provgate_console.hub import CLOSED, Hub, Tab, TooManyTabsError
from provgate_console.login import LoginGate, Session
from provgate_console.site import BUILD_COMMAND, Site
from provgate_console.sse import KEEPALIVE

API_SCHEMA = "provgate.console/1"
CSRF_HEADER = "x-provgate-csrf"
KEEPALIVE_SECONDS = 15.0
LOGIN_REFUSED = (
    "This login link is wrong, was already used or has expired. "
    "Restart provgate-console and open the new link it prints.\n"
)
NOT_BUILT = f"The web app is not built. Build it with: {BUILD_COMMAND}\n"
_APPROVAL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
logger = logging.getLogger("provgate_console")


@dataclass(frozen=True, slots=True)
class Listen:
    """The address the console is bound to."""

    host: str
    port: int

    @property
    def cookie_name(self) -> str:
        """Cookies are shared between ports, so two consoles need two names."""
        return f"provgate_console_{self.port}"


class Console:
    def __init__(
        self,
        *,
        listen: Listen,
        login: LoginGate,
        hub: Hub,
        follower: Follower,
        client: GatewayClient | None,
        site: Site,
        keepalive_seconds: float = KEEPALIVE_SECONDS,
    ) -> None:
        self._listen = listen
        self._login = login
        self._hub = hub
        self._follower = follower
        self._client = client
        self._site = site
        self._keepalive = keepalive_seconds

    def asgi(self) -> ASGIApp:
        """The routes inside the guard, so that error pages pass through it too."""
        app = Starlette(
            routes=[
                Route("/login", self.login, methods=["GET"]),
                Route("/api/health", self.health, methods=["GET"]),
                Route("/api/session", self.session, methods=["GET"]),
                Route("/api/events", self.events, methods=["GET"]),
                Route("/api/approvals", self.approvals, methods=["GET"]),
                Route("/api/approvals/{approval_id}/approve", self.approve, methods=["POST"]),
                Route("/api/approvals/{approval_id}/deny", self.deny, methods=["POST"]),
                Route("/{path:path}", self.file, methods=["GET"]),
            ],
            exception_handlers={
                ApiError: _api_error,
                HTTPException: _http_error,
                Exception: _unexpected,
            },
            lifespan=self._lifespan,
        )
        return Guard(app, own_hosts(self._listen.host, self._listen.port))

    def end_streams(self) -> None:
        """Let every tab's response finish, so that shutdown does not wait for tabs."""
        self._hub.close()

    @asynccontextmanager
    async def _lifespan(self, _: Starlette) -> AsyncIterator[None]:
        self._follower.start()
        try:
            yield
        finally:
            await self._follower.stop()
            if self._client is not None:
                await self._client.aclose()

    # ---- session ----------------------------------------------------------------

    async def login(self, request: Request) -> Response:
        if self._find_session(request) is None:
            session = self._login.redeem(request.query_params.get("code", ""))
            if session is None:
                logger.warning("A login link was refused: wrong, already used or expired.")
                return PlainTextResponse(LOGIN_REFUSED, status_code=403)
            cookie = f"{self._listen.cookie_name}={session.cookie}"
            headers = {
                "location": "/",
                "set-cookie": f"{cookie}; Path=/; HttpOnly; SameSite=Strict",
            }
            return Response(status_code=303, headers=headers)
        return Response(status_code=303, headers={"location": "/"})

    def _find_session(self, request: Request) -> Session | None:
        return self._login.find(request.cookies.get(self._listen.cookie_name, ""))

    def _need_session(self, request: Request) -> Session:
        session = self._find_session(request)
        if session is None:
            raise ApiError(401, "no_session")
        return session

    async def health(self, _: Request) -> Response:
        return JSONResponse({"status": "ok", "console_version": __version__})

    async def session(self, request: Request) -> Response:
        session = self._need_session(request)
        return JSONResponse(
            {
                "schema": API_SCHEMA,
                "console_version": __version__,
                "csrf": session.csrf,
                "gateway": self._follower.status.to_json(),
            }
        )

    # ---- live -------------------------------------------------------------------

    async def events(self, request: Request) -> Response:
        self._need_session(request)
        try:
            tab = self._hub.open(self._follower.greeting())
        except TooManyTabsError:
            raise ApiError(503, "too_many_tabs") from None
        return TabResponse(self._hub, tab, self._keepalive)

    async def approvals(self, request: Request) -> Response:
        self._need_session(request)
        try:
            return _forwarded(await self._gateway().approvals())
        except GatewayError as error:
            raise self._as_api_error(error) from None

    async def approve(self, request: Request) -> Response:
        return _forwarded(await self._resolve(request, "approve"))

    async def deny(self, request: Request) -> Response:
        return _forwarded(await self._resolve(request, "deny"))

    async def _resolve(self, request: Request, resolution: Resolution) -> JsonObject:
        session = self._need_session(request)
        if not names_own_origin(request):
            raise ApiError(403, "bad_origin")
        if not session.csrf_matches(request.headers.get(CSRF_HEADER, "")):
            raise ApiError(403, "bad_csrf")
        approval_id = str(request.path_params["approval_id"])
        if not _APPROVAL_ID.fullmatch(approval_id):
            raise ApiError(404, "unknown_approval")
        try:
            return await self._gateway().resolve(approval_id, resolution)
        except GatewayError as error:
            raise self._as_api_error(error) from None

    def _gateway(self) -> GatewayClient:
        if self._client is None:
            raise ApiError(503, "gateway_unavailable")
        return self._client

    def _as_api_error(self, error: GatewayError) -> ApiError:
        if isinstance(error, UnknownApprovalError):
            return ApiError(404, "unknown_approval")
        if isinstance(error, ApprovalNotPendingError):
            return ApiError(409, "approval_not_pending")
        if isinstance(error, TokenRejectedError):
            self._follower.token_rejected()
        return ApiError(503, "gateway_unavailable")

    # ---- the web app ------------------------------------------------------------

    async def file(self, request: Request) -> Response:
        # Not the route's parameter: its pattern forgives a trailing newline.
        path = str(request.scope["path"]).removeprefix("/")
        found = await run_in_threadpool(self._site.read, path)
        if found is not None:
            cache = "max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            headers = {"cache-control": cache}
            return Response(found.content, media_type=found.media_type, headers=headers)
        if path in ("", "index.html"):
            return PlainTextResponse(NOT_BUILT, status_code=503)
        raise ApiError(404, "not_found")


class TabResponse(StreamingResponse):
    """The event stream of one tab. The tab leaves the hub however the response ends,
    also when the browser is gone before the stream starts."""

    def __init__(self, hub: Hub, tab: Tab, keepalive: float) -> None:
        super().__init__(_frames(tab, keepalive), media_type="text/event-stream")
        self._hub = hub
        self._tab = tab

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._hub.leave(self._tab)
            if self._tab.dropped:
                logger.warning("A slow tab missed %d events.", self._tab.dropped)


async def _frames(tab: Tab, keepalive: float) -> AsyncIterator[bytes]:
    while (item := await tab.next(keepalive)) is not CLOSED:
        yield KEEPALIVE if item is None else item


def _forwarded(answer: JsonObject) -> Response:
    """Gateway JSON as ASCII: an argument may hold a lone surrogate, which UTF-8 cannot."""
    return Response(dump(answer), media_type="application/json")


async def _api_error(_: Request, error: Exception) -> Response:
    assert isinstance(error, ApiError)
    return refusal(error.status, error.code)


async def _http_error(_: Request, error: Exception) -> Response:
    assert isinstance(error, HTTPException)
    if error.status_code == 405:
        return refusal(405, "method_not_allowed")
    return refusal(404, "not_found")


async def _unexpected(_: Request, __: Exception) -> Response:
    return refusal(500, "internal_error")
