"""The one-time login link and the browser session behind it.

Responsibility: one random code per console start, which works once and
expires, and the session it gives: a cookie value and a CSRF token. All three
are 256-bit random values compared in constant time. There is one code, so
there is at most one session; it ends with the process. It must not log or
show a code, cookie or CSRF token in ``repr``.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

CODE_SECONDS = 600.0
_BYTES = 32


@dataclass(frozen=True, slots=True)
class Session:
    cookie: str = field(repr=False)
    csrf: str = field(repr=False)

    def csrf_matches(self, presented: str) -> bool:
        return same(self.csrf, presented)


def same(expected: str, presented: str) -> bool:
    """Constant-time comparison that accepts any text."""
    return hmac.compare_digest(expected.encode(), presented.encode("utf-8", "surrogatepass"))


class LoginGate:
    __slots__ = ("_clock", "_code", "_expires", "_session")

    def __init__(
        self, seconds: float = CODE_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._clock = clock
        self._code: str | None = secrets.token_urlsafe(_BYTES)
        self._expires = clock() + seconds
        self._session: Session | None = None

    def path(self) -> str:
        """The path of the login link. Print it once, at start."""
        return f"/login?code={self._code}"

    def redeem(self, presented: str) -> Session | None:
        """A new session for the right code, once and before it expires."""
        if self._code is None or self._clock() >= self._expires:
            return None
        if not same(self._code, presented):
            return None
        self._code = None
        self._session = Session(secrets.token_urlsafe(_BYTES), secrets.token_urlsafe(_BYTES))
        return self._session

    def find(self, cookie: str) -> Session | None:
        session = self._session
        return session if session is not None and same(session.cookie, cookie) else None
