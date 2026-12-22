"""The one-time login link and the browser session behind it.

Responsibility: one login code at a time, which works once and expires, and the
sessions it gives. A session is a cookie value and a page key that belong
together, and a CSRF token. Cookies are shared between the ports of a host, so
any program on another loopback port may be sent the cookie. The page key is
what it cannot get: the browser receives it in a URL fragment and keeps it per
origin, and it opens only the session it was made with. All are 256-bit random
values compared in constant time. It must not log them or show one in ``repr``.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

CODE_SECONDS = 600.0
MAX_SESSIONS = 8
_BYTES = 32


@dataclass(frozen=True, slots=True)
class Session:
    cookie: str = field(repr=False)
    page_key: str = field(repr=False)
    csrf: str = field(repr=False)

    def landing(self) -> str:
        """Where the browser goes after signing in. A fragment is not sent to any server."""
        return f"/#key={self.page_key}"

    def csrf_matches(self, presented: str) -> bool:
        return same(self.csrf, presented)


def same(expected: str, presented: str) -> bool:
    """Constant-time comparison that accepts any text."""
    return hmac.compare_digest(expected.encode(), presented.encode("utf-8", "surrogatepass"))


@dataclass(frozen=True, slots=True)
class Login:
    """A new session, and the one that had to end for it."""

    session: Session
    ended: Session | None


class LoginGate:
    """Holds at most ``MAX_SESSIONS`` sessions. One more login ends the session that
    signed in longest ago."""

    __slots__ = ("_clock", "_code", "_expires", "_seconds", "_sessions")

    def __init__(
        self, seconds: float = CODE_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._clock = clock
        self._seconds = seconds
        self._sessions: deque[Session] = deque()
        self._code: str | None = None
        self._expires = 0.0

    def new_path(self) -> str:
        """The path of a new login link. An older link that was not used ends here."""
        self._code = _random()
        self._expires = self._clock() + self._seconds
        return f"/login?code={self._code}"

    def redeem(self, presented: str) -> Login | None:
        """A new session for the right code, once and before it expires."""
        if self._code is None or self._clock() >= self._expires:
            return None
        if not same(self._code, presented):
            return None
        self._code = None
        ended = self._sessions.popleft() if len(self._sessions) >= MAX_SESSIONS else None
        session = Session(cookie=_random(), page_key=_random(), csrf=_random())
        self._sessions.append(session)
        return Login(session, ended)

    def knows(self, cookies: Iterable[str]) -> bool:
        sent = tuple(cookies)
        return sum(_holds(session, sent) for session in self._sessions) > 0

    def find(self, cookies: Iterable[str], page_key: str) -> Session | None:
        """The session that has one of the cookies and this page key. Every session is
        compared in both parts, so the time does not tell which part was wrong."""
        sent = tuple(cookies)
        found: Session | None = None
        for session in self._sessions:
            if _holds(session, sent) & same(session.page_key, page_key):
                found = session
        return found


def _holds(session: Session, cookies: tuple[str, ...]) -> bool:
    return sum(same(session.cookie, cookie) for cookie in cookies) > 0


def _random() -> str:
    return secrets.token_urlsafe(_BYTES)
