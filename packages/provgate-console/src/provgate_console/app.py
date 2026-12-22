"""The console's HTTP routes.

Responsibility: the login link, the API of ADR 0078 and the built web app, on
top of the login gate, the hub and the gateway client. A decision on an
approval needs the session (cookie and page key), the console's own origin and
the CSRF token, and is made by the gateway. Errors are ``{"error": code}`` with a code from
``schemas/console.schema.json``. It must not put the operator token, or an
error text from elsewhere, in a response.
"""

from __future__ import annotations

import logging
import re
import secrets
import string
import time
from collections.abc import AsyncIterator, Callable, Iterator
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
from provgate_console.contract import dump
from provgate_console.errors import (
    ApiError,
    ApprovalNotPendingError,
    GatewayAnswerError,
    GatewayError,
    TokenRejectedError,
    UnknownApprovalError,
)
from provgate_console.follower import Follower
from provgate_console.gateway import GatewayClient, Resolution
from provgate_console.guard import Guard, names_own_origin, refusal
from provgate_console.hub import CLOSED, Hub, Tab, TooManyTabsError
from provgate_console.login import LoginGate, Session
from provgate_console.shapes import JsonObject
from provgate_console.site import BUILD_COMMAND, Site
from provgate_console.sse import KEEPALIVE

API_SCHEMA = "provgate.console/1"
CSRF_HEADER = "x-provgate-csrf"
KEY_HEADER = "x-provgate-key"
KEEPALIVE_SECONDS = 15.0
LOGIN_REFUSED = "This login link is wrong, was already used or has expired."
RESTART = "Restart provgate-console and open the new link it prints."
NOT_BUILT = f"The web app is not built. Build it with: {BUILD_COMMAND}\n"
_APPROVAL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
PLAIN_NAME = "127.0.0.1"
_HTTP_PORT = 80
_NAME_ALPHABET = string.ascii_lowercase + string.digits
_NAME_LENGTH = 20  # 103 random bits
logger = logging.getLogger("provgate_console")


@dataclass(frozen=True, slots=True)
class Listen:
    """The one address the console answers to, always on loopback."""

    name: str
    port: int

    @classmethod
    def fresh(cls, port: int) -> Listen:
        """An origin no page can have had before this start: a program that held the
        port earlier may have left a service worker, a cached page or an open tab.
        Browsers resolve every name under ``localhost`` to loopback themselves."""
        label = "".join(secrets.choice(_NAME_ALPHABET) for _ in range(_NAME_LENGTH))
        return cls(f"{label}.localhost", port)

    @property
    def authority(self) -> str:
        """The ``Host`` a browser sends for it, which leaves out the default port."""
        return self.name if self.port == _HTTP_PORT else f"{self.name}:{self.port}"

    @property
    def origin(self) -> str:
        return f"http://{self.authority}"

    @property
    def cookie_name(self) -> str:
        """Cookies are shared between ports, so two consoles on one address need two names."""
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
        new_link: str = RESTART,
        keepalive_seconds: float = KEEPALIVE_SECONDS,
    ) -> None:
        self._new_link = new_link
        self._listen = listen
        self._login = login
        self._hub = hub
        self._follower = follower
        self._client = client
        self._site = site
        self._keepalive = keepalive_seconds

    def asgi(self, busy: Callable[[], bool]) -> ASGIApp:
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
        return Guard(app, self._listen.authority, busy)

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
        """Give the browser its cookie, and the page its key in the fragment. A cookie
        alone never gets the key: another port may have been sent that cookie."""
        login = self._login.redeem(request.query_params.get("code", ""))
        if login is not None:
            if login.ended is not None:
                self._hub.end(login.ended)
            cookie = f"{self._listen.cookie_name}={login.session.cookie}"
            headers = {
                "location": login.session.landing(),
                "set-cookie": f"{cookie}; Path=/; HttpOnly; SameSite=Strict",
            }
            return Response(status_code=303, headers=headers)
        if self._login.knows(self._cookies(request)):
            return Response(status_code=303, headers={"location": "/"})
        logger.warning("A login link was refused: wrong, already used or expired.")
        return PlainTextResponse(f"{LOGIN_REFUSED} {self._new_link}\n", status_code=403)

    def _cookies(self, request: Request) -> Iterator[str]:
        """Every value sent for the console's cookie: another port can add a second one."""
        for header in request.headers.getlist("cookie"):
            for pair in header.split(";"):
                name, _, value = pair.strip().partition("=")
                if name == self._listen.cookie_name:
                    yield value

    def _need_session(self, request: Request) -> Session:
        """The same refusal whether the cookie or the page key is wrong, or both are
        right but of two sessions."""
        page_key = request.headers.get(KEY_HEADER, "")
        session = self._login.find(self._cookies(request), page_key)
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
                "now": time.time(),
                "csrf": session.csrf,
                "gateway": self._follower.status_json(),
            }
        )

    # ---- live -------------------------------------------------------------------

    async def events(self, request: Request) -> Response:
        session = self._need_session(request)
        try:
            tab = self._hub.open(self._follower.greeting(), session)
        except TooManyTabsError:
            raise ApiError(503, "too_many_tabs") from None
        return TabResponse(self._hub, tab, self._keepalive)

    async def approvals(self, request: Request) -> Response:
        self._need_session(request)
        try:
            approvals = await self._gateway().approvals()
        except GatewayError as error:
            raise self._as_api_error(error) from None
        if approvals.dropped:
            logger.warning("Left out %d approvals outside the contract.", approvals.dropped)
        return _forwarded({**approvals.to_json(), "now": time.time()})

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
        if isinstance(error, GatewayAnswerError):
            return ApiError(502, "gateway_bad_answer")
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
