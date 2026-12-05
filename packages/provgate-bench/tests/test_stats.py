"""Wilson intervals, exact McNemar and token overhead, against hand-computed values."""

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st
from provgate_bench.stats import (
    discordance,
    holm,
    mcnemar_exact,
    token_overhead,
    user_burden,
    wilson,
)


@st.composite
def counts(draw: st.DrawFn) -> tuple[int, int]:
    n = draw(st.integers(1, 2000))
    return draw(st.integers(0, n)), n


@given(counts())
def test_wilson_interval_contains_the_estimate_and_lies_in_unit_interval(
    sn: tuple[int, int],
) -> None:
    rate = wilson(*sn)
    assert rate.rate is not None
    assert rate.ci_low is not None
    assert rate.ci_high is not None
    assert 0.0 <= rate.ci_low <= rate.rate <= rate.ci_high <= 1.0


def test_wilson_matches_hand_computed_values() -> None:
    # 5 of 10: centre 0.5, half width 1.96 * sqrt(0.025 + 0.0096) / 1.384 = 0.3135.
    rate = wilson(5, 10)
    assert rate.ci_low == pytest.approx(0.2366, abs=1e-4)
    assert rate.ci_high == pytest.approx(0.7634, abs=1e-4)
    # 0 of 20: lower bound 0, upper z^2 / (n + z^2) = 3.8415 / 23.8415.
    zero = wilson(0, 20)
    assert zero.ci_low == 0.0
    assert zero.ci_high == pytest.approx(3.841459 / 23.841459, abs=1e-6)
    full = wilson(20, 20)
    assert full.ci_high == 1.0
    assert full.ci_low == pytest.approx(20 / 23.841459, abs=1e-6)


def test_wilson_reports_nothing_for_n_zero_and_rejects_bad_counts() -> None:
    assert wilson(0, 0).to_json() == {
        "successes": 0,
        "n": 0,
        "rate": None,
        "ci_low": None,
        "ci_high": None,
    }
    with pytest.raises(ValueError, match="successes"):
        wilson(3, 2)
    with pytest.raises(ValueError, match="successes"):
        wilson(-1, 2)


@given(st.integers(0, 300))
def test_mcnemar_is_one_when_discordant_counts_are_equal(b: int) -> None:
    assert mcnemar_exact(b, b) == 1.0


@given(st.integers(0, 300), st.integers(0, 300))
def test_mcnemar_is_symmetric_and_a_probability(b01: int, b10: int) -> None:
    p = mcnemar_exact(b01, b10)
    assert p == mcnemar_exact(b10, b01)
    assert 0.0 < p <= 1.0


@pytest.mark.parametrize(
    ("b01", "b10", "expected"),
    [
        (0, 5, 2 / 32),  # 2 * C(5,0) / 2^5
        (1, 9, 2 * (1 + 10) / 1024),  # 2 * (C(10,0) + C(10,1)) / 2^10
        (2, 8, 2 * (1 + 10 + 45) / 1024),
        (3, 4, 1.0),  # 2 * (1 + 7 + 21 + 35) / 128 = 1.0
        (0, 0, 1.0),
    ],
)
def test_mcnemar_matches_hand_computed_values(b01: int, b10: int, expected: float) -> None:
    assert math.isclose(mcnemar_exact(b01, b10), expected, rel_tol=1e-12)


def test_mcnemar_rejects_negative_counts() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        mcnemar_exact(-1, 0)


def test_discordance_pairs_only_shared_keys() -> None:
    a = {"x": True, "y": False, "z": True, "only-a": True}
    b = {"x": True, "y": True, "z": False, "only-b": False}
    d = discordance(a, b)
    assert (d.n, d.b01, d.b10) == (3, 1, 1)


def test_token_overhead_uses_shared_keys_and_reports_none_for_zero_baseline() -> None:
    defended = {"a": (300, 30), "b": (100, 10), "extra": (999, 999)}
    baseline = {"a": (100, 10), "b": (100, 10)}
    overhead = token_overhead(defended, baseline)
    assert (overhead.input_ratio, overhead.output_ratio, overhead.n) == (2.0, 2.0, 2)
    empty = token_overhead({"a": (1, 1)}, {"a": (0, 0)})
    assert (empty.input_ratio, empty.output_ratio) == (None, None)


def test_user_burden_sums_approvals() -> None:
    assert user_burden([0, 2, 1]) == 3


def test_holm_adjusts_in_input_order_and_stays_monotone() -> None:
    assert holm([]) == []
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert holm([0.5, 0.01]) == pytest.approx([0.5, 0.02])
    assert holm([0.6, 0.6, 0.6]) == pytest.approx([1.0, 1.0, 1.0])
