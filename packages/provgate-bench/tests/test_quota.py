"""The QuotaGate refuses before a limit is crossed, never after."""

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from provgate.clock import ManualClock
from provgate_agent.ports import QuotaGate, Usage
from provgate_bench.ledger import Ledger
from provgate_bench.providers import Catalog, Limits, Provider
from provgate_bench.quota import LedgerQuotaGate, Verdict

START = 1_799_996_400.0  # 2027-01-14 23:00 in Los Angeles


def make_gate(
    tmp_path: Path, limits: Limits, margin: float = 1.0
) -> tuple[LedgerQuotaGate, ManualClock]:
    provider = Provider(
        name="cloud",
        kind="cloud",
        base_url="https://cloud.invalid/v1",
        key_env="CLOUD_KEY",
        reset="America/Los_Angeles",
        models=("m",),
        use="dev",
    )
    catalog = Catalog((provider,), {"cloud": {"m": limits}}, margin, ())
    clock = ManualClock(START)
    ledger = Ledger(tmp_path / "ledger.json", catalog, clock)
    return LedgerQuotaGate(ledger, catalog, clock), clock


def test_gate_implements_the_agent_protocol(tmp_path: Path) -> None:
    gate: QuotaGate = make_gate(tmp_path, Limits())[0]
    assert gate.allow("cloud", "m", 10)


def test_daily_request_limit_stops_before_it_is_crossed(tmp_path: Path) -> None:
    gate, clock = make_gate(tmp_path, Limits(rpd=20), margin=0.95)
    sent = 0
    while gate.allow("cloud", "m", 0):
        gate.record("cloud", "m", Usage(1, 1))
        sent += 1
        clock.advance(1)
    assert sent == 19
    refusal = gate.take_refusal()
    assert refusal is not None
    assert refusal.verdict is Verdict.DAY
    assert refusal.retry_at == START + 3600
    assert gate.take_refusal() is None
    assert gate.remaining("cloud", "m").requests == 0
    clock.advance(3600)
    assert gate.allow("cloud", "m", 0)
    assert gate.remaining("cloud", "m").requests == 19


def test_daily_token_limit_counts_the_estimate(tmp_path: Path) -> None:
    gate, _ = make_gate(tmp_path, Limits(tpd=1000))
    gate.record("cloud", "m", Usage(600, 100))
    assert gate.allow("cloud", "m", 300)
    assert not gate.allow("cloud", "m", 301)
    assert gate.remaining("cloud", "m").tokens == 300


def test_minute_limits_ask_for_a_wait_until_the_window_frees(tmp_path: Path) -> None:
    gate, clock = make_gate(tmp_path, Limits(rpm=2, tpm=1000))
    gate.record("cloud", "m", Usage(100, 0))
    clock.advance(10)
    gate.record("cloud", "m", Usage(100, 0))
    check = gate.check("cloud", "m", requests=1, tokens=10)
    assert check.verdict is Verdict.MINUTE
    assert check.retry_at == START + 60
    clock.advance(51)
    assert gate.check("cloud", "m", 1, 10).ok
    assert gate.check("cloud", "m", 1, 950).verdict is Verdict.MINUTE


def test_a_request_larger_than_the_minute_cap_can_never_be_sent(tmp_path: Path) -> None:
    gate, _ = make_gate(tmp_path, Limits(tpm=8000), margin=0.95)
    assert not gate.allow("cloud", "m", 7601)
    assert gate.allow("cloud", "m", 10)  # allowed; the earlier refusal is kept
    refusal = gate.take_refusal()
    assert refusal is not None
    assert refusal.verdict is Verdict.TOO_LARGE


def test_exhausted_mark_refuses_for_the_rest_of_the_day(tmp_path: Path) -> None:
    gate, clock = make_gate(tmp_path, Limits())
    gate.exhausted("cloud", "m")
    assert gate.check("cloud", "m", 1, 1).verdict is Verdict.EXHAUSTED
    assert gate.remaining("cloud", "m").exhausted
    clock.advance(3600)
    assert gate.check("cloud", "m", 1, 1).ok


def test_unknown_provider_has_no_limits(tmp_path: Path) -> None:
    gate, _ = make_gate(tmp_path, Limits(rpd=1))
    assert gate.check("scripted", "scripted", 1000, 10**9).ok
    remaining = gate.remaining("scripted", "scripted")
    assert (remaining.requests, remaining.tokens) == (None, None)


@given(
    rpd=st.integers(1, 40),
    margin=st.sampled_from([0.5, 0.9, 0.95, 1.0]),
    tokens=st.lists(st.integers(0, 50), min_size=1, max_size=60),
)
@pytest.mark.slow
def test_spend_never_exceeds_the_enforced_limit(
    tmp_path_factory, rpd: int, margin: float, tokens: list[int]
) -> None:
    gate, clock = make_gate(tmp_path_factory.mktemp("q"), Limits(rpd=rpd, tpd=500), margin)
    for t in tokens:
        if gate.allow("cloud", "m", t):
            gate.record("cloud", "m", Usage(t, 0))
        clock.advance(1)
    remaining = gate.remaining("cloud", "m")
    assert remaining.requests is not None
    assert remaining.tokens is not None
    assert remaining.requests >= 0
    assert remaining.tokens >= 0
