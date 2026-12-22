"""Tells the audit log and the event stream that an approval ran out.

Responsibility: one timer for the earliest deadline the ``ApprovalBroker``
holds, set again after it fires, so an expiry is announced when it happens
even if no call or request comes in. ``announce`` does the same at once. The
broker hands out each expired request once, so each is announced once. All of
it runs on the gateway's event loop, as answers to approvals do, so an answer
and the expiry of one request never overlap. Requests are held in memory only:
those still open when the gateway stops are not announced, and a restarted
gateway does not know them. It must not decide what has expired.
"""

from __future__ import annotations

import asyncio
import logging

from provgate.gateway.recorder import Recorder
from provgate.ports import ApprovalBroker

_log = logging.getLogger(__name__)


class ExpiryWatch:
    __slots__ = ("_approvals", "_closed", "_loop", "_recorder", "_timer")

    def __init__(self, approvals: ApprovalBroker, recorder: Recorder) -> None:
        self._approvals = approvals
        self._recorder = recorder
        self._loop: asyncio.AbstractEventLoop | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._closed = False

    def watch(self) -> None:
        """Announce what is due and see to it that the rest will be. Call it on the
        event loop after each request to the broker."""
        try:
            self.announce()
        finally:
            self._arm()

    def _arm(self) -> None:
        loop = asyncio.get_running_loop()
        if self._closed or (self._timer is not None and self._loop is loop):
            return
        seconds = self._approvals.seconds_to_expiry()
        if seconds is not None:
            self._loop = loop
            self._timer = loop.call_later(seconds, self._due)

    def announce(self) -> None:
        """The broker has handed these requests out and does not do so again, so a
        failure with one of them, whatever it is, must not lose the ones after it."""
        for request in self._approvals.take_expired():
            try:
                self._recorder.approval_resolved(request.approval_id, "expired", request.call_hash)
            except Exception as exc:
                reason = type(exc).__name__
                _log.error("an approval ran out and this was not announced (%s)", reason)

    def close(self) -> None:
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _due(self) -> None:
        self._timer = None
        self.watch()
