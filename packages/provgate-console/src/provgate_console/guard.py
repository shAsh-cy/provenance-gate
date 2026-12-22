"""Checks and headers that apply to every request.

Responsibility: ASGI middleware that refuses a ``Host`` that is not the
console's own (DNS rebinding), refuses API requests that a page of another
origin caused, and puts the security headers on every response, refusals
included. It must not know about sessions.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# deploy/cloudflare/_headers without its connect-src entries for a gateway on
# this machine: the page talks to the console only.
CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "font-src 'self'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
        "object-src 'none'",
    ]
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
PRIVATE_PREFIXES = ("/api/", "/login")
_HTTP_PORT = 80


def own_hosts(host: str, port: int) -> frozenset[str]:
    """The ``Host`` values of a console bound to ``host:port``."""
    names = {f"[{host}]" if ":" in host else host, "127.0.0.1", "localhost", "[::1]"}
    hosts = {f"{name}:{port}" for name in names}
    return frozenset(hosts | names if port == _HTTP_PORT else hosts)


def own_origin(headers: Headers) -> str:
    return f"http://{headers.get('host', '').lower()}"


def refusal(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


class Guard:
    __slots__ = ("_app", "_hosts")

    def __init__(self, app: ASGIApp, hosts: frozenset[str]) -> None:
        self._app = app
        self._hosts = hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        refused = self._refuse(scope)
        app = self._app if refused is None else refused
        await app(scope, receive, _with_headers(send, scope["path"]))

    def _refuse(self, scope: Scope) -> JSONResponse | None:
        headers = Headers(scope=scope)
        if headers.get("host", "").lower() not in self._hosts:
            return refusal(403, "bad_host")
        private = scope["path"].startswith(PRIVATE_PREFIXES)
        # Starlette answers HEAD on every GET route: it would use up a login
        # code or open a stream without a reader.
        if private and scope["method"] == "HEAD":
            return refusal(405, "method_not_allowed")
        if scope["path"].startswith("/api/") and not _same_origin(headers):
            return refusal(403, "bad_origin")
        return None


def _same_origin(headers: Headers) -> bool:
    """False when the browser says another origin caused the request. A page on
    another local port is same-site, so the cookie alone does not stop it."""
    origins = headers.getlist("origin")
    if any(origin != own_origin(headers) for origin in origins):
        return False
    return headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")


def _with_headers(send: Send, path: str) -> Callable[[Message], Coroutine[None, None, None]]:
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = MutableHeaders(scope=message)
            for name, value in SECURITY_HEADERS.items():
                headers[name] = value
            if path.startswith(PRIVATE_PREFIXES):
                headers["Cache-Control"] = "no-store"
        await send(message)

    return wrapped


def names_own_origin(request: Request) -> bool:
    """True when the request names its origin and it is the console's own."""
    return request.headers.getlist("origin") == [own_origin(request.headers)]
