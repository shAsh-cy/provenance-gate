"""The ledger-backed QuotaGate: decide before a request whether it stays inside the limits.

Responsibility: implement ``provgate_agent.ports.QuotaGate`` over the Ledger and
the configured limits so that a request is refused when sending it would take
the day's or the minute's spend past ``floor(limit * margin)``. A refused
request is never sent, so the bench stops before a limit and never after it.
Refusals are kept so that the scheduler can tell a minute wait from a day's
end. It must not send requests, sleep, or retry.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from provgate.ports import Clock
from provgate_agent.ports import Usage

from provgate_bench.ledger import WINDOW_SECONDS, Ledger
from provgate_bench.providers import Catalog, Limits, next_reset


class Verdict(StrEnum):
    OK = "ok"
    MINUTE = "minute"
    """A per-minute limit would be crossed; retry after ``retry_at``."""
    DAY = "day"
    """A daily limit would be crossed; retry on the next quota day."""
    EXHAUSTED = "exhausted"
    """Marked exhausted for today after repeated rate-limit responses."""
    TOO_LARGE = "too_large"
    """One request is larger than a token limit; it can never be sent to this model."""


@dataclass(frozen=True, slots=True)
class Check:
    verdict: Verdict
    provider: str
    model: str
    retry_at: float | None
    reason: str

    @property
    def ok(self) -> bool:
        return self.verdict is Verdict.OK


@dataclass(frozen=True, slots=True)
class Remaining:
    """What is left today under the enforced limits; None means no limit."""

    day: str
    requests: int | None
    tokens: int | None
    exhausted: bool


class LedgerQuotaGate:
    """QuotaGate over a Ledger. ``check`` is the pure question; ``allow`` remembers refusals."""

    def __init__(self, ledger: Ledger, catalog: Catalog, clock: Clock) -> None:
        self._ledger = ledger
        self._catalog = catalog
        self._clock = clock
        self._refusals: list[Check] = []

    # ---- QuotaGate ----------------------------------------------------------------

    def allow(self, provider: str, model: str, estimated_tokens: int) -> bool:
        check = self.check(provider, model, requests=1, tokens=estimated_tokens)
        if not check.ok:
            self._refusals.append(check)
        return check.ok

    def record(self, provider: str, model: str, usage: Usage) -> None:
        self._ledger.add(provider, model, usage)

    def exhausted(self, provider: str, model: str) -> None:
        """Mark the model exhausted for its quota day and keep the refusal, so the
        scheduler pauses the model instead of treating the client's error as a defect."""
        self._ledger.mark_exhausted(provider, model)
        reason = "repeated rate-limit answers"
        self._refusals.append(self._day_check(Verdict.EXHAUSTED, provider, model, reason))

    # ---- for the scheduler and keys-check ------------------------------------------

    def check(self, provider: str, model: str, requests: int, tokens: int) -> Check:
        """Would ``requests`` more requests totalling ``tokens`` tokens stay inside every limit?"""
        if self._ledger.is_exhausted(provider, model):
            return self._day_check(Verdict.EXHAUSTED, provider, model, "marked exhausted today")
        limits = self._catalog.enforced_limits(provider, model)
        for verdict in (
            self._too_large(limits, provider, model, requests, tokens),
            self._day(limits, provider, model, requests, tokens),
            self._minute(limits, provider, model, tokens),
        ):
            if verdict is not None:
                return verdict
        return Check(Verdict.OK, provider, model, None, "within limits")

    def take_refusal(self) -> Check | None:
        """The most severe refusal since the last call, then forget them all."""
        refusals, self._refusals = self._refusals, []
        if not refusals:
            return None
        return max(refusals, key=lambda c: _SEVERITY[c.verdict])

    def remaining(self, provider: str, model: str) -> Remaining:
        limits = self._catalog.enforced_limits(provider, model)
        spent = self._ledger.today(provider, model)
        return Remaining(
            day=self._ledger.day(provider),
            requests=None if limits.rpd is None else max(limits.rpd - spent.requests, 0),
            tokens=None if limits.tpd is None else max(limits.tpd - spent.tokens, 0),
            exhausted=self._ledger.is_exhausted(provider, model),
        )

    # ---- rules ----------------------------------------------------------------------

    def _too_large(
        self, limits: Limits, provider: str, model: str, requests: int, tokens: int
    ) -> Check | None:
        per_request = tokens // max(requests, 1)
        for name, limit in (("tokens a minute", limits.tpm), ("tokens a day", limits.tpd)):
            if limit is not None and per_request > limit:
                reason = f"one request of about {per_request} tokens exceeds {name} ({limit})"
                return Check(Verdict.TOO_LARGE, provider, model, None, reason)
        return None

    def _day(
        self, limits: Limits, provider: str, model: str, requests: int, tokens: int
    ) -> Check | None:
        spent = self._ledger.today(provider, model)
        if limits.rpd is not None and spent.requests + requests > limits.rpd:
            reason = f"daily requests {spent.requests} of {limits.rpd} enforced"
            return self._day_check(Verdict.DAY, provider, model, reason)
        if limits.tpd is not None and spent.tokens + tokens > limits.tpd:
            reason = f"daily tokens {spent.tokens} of {limits.tpd} enforced"
            return self._day_check(Verdict.DAY, provider, model, reason)
        return None

    def _minute(self, limits: Limits, provider: str, model: str, tokens: int) -> Check | None:
        window = self._ledger.window(provider, model)
        if window.oldest is None:
            return None
        retry_at = window.oldest + WINDOW_SECONDS
        if limits.rpm is not None and window.requests + 1 > limits.rpm:
            reason = f"requests this minute {window.requests} of {limits.rpm} enforced"
            return Check(Verdict.MINUTE, provider, model, retry_at, reason)
        if limits.tpm is not None and window.tokens + tokens > limits.tpm:
            reason = f"tokens this minute {window.tokens} of {limits.tpm} enforced"
            return Check(Verdict.MINUTE, provider, model, retry_at, reason)
        return None

    def _day_check(self, verdict: Verdict, provider: str, model: str, reason: str) -> Check:
        reset = next_reset(self._clock.now(), self._catalog.zone(provider))
        return Check(verdict, provider, model, reset, reason)


_SEVERITY = {
    Verdict.OK: 0,
    Verdict.MINUTE: 1,
    Verdict.DAY: 2,
    Verdict.EXHAUSTED: 3,
    Verdict.TOO_LARGE: 4,
}
