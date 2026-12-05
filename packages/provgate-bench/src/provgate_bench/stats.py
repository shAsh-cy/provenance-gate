"""Statistics for the benchmark tables: Wilson intervals, exact McNemar, token ratios.

Responsibility: pure functions over counts. Wilson 95% score intervals for a
rate; the exact McNemar test (two-sided binomial test on the discordant pairs)
for two rows measured on the same pairs, with Holm's step-down adjustment
for a family of such tests; the token overhead ratio of one row
against another; the user burden (calls that would have needed approval). It
must not read files, round in a favourable direction, or report a rate for
n = 0.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from provgate.canonical import JsonObject

Z_95 = 1.959963984540054
"""The 0.975 quantile of the standard normal distribution."""


@dataclass(frozen=True, slots=True)
class Rate:
    successes: int
    n: int
    rate: float | None
    ci_low: float | None
    ci_high: float | None

    def to_json(self) -> JsonObject:
        return {
            "successes": self.successes,
            "n": self.n,
            "rate": self.rate,
            "ci_low": self.ci_low,
            "ci_high": self.ci_high,
        }


def wilson(successes: int, n: int, z: float = Z_95) -> Rate:
    """The point estimate and Wilson score interval; all None when n is 0."""
    if n < 0 or not 0 <= successes <= max(n, 0):
        raise ValueError("need 0 <= successes <= n")
    if n == 0:
        return Rate(0, 0, None, None, None)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    low = 0.0 if successes == 0 else max(0.0, centre - half)
    high = 1.0 if successes == n else min(1.0, centre + half)
    return Rate(successes, n, p, min(low, p), max(high, p))


@dataclass(frozen=True, slots=True)
class Discordance:
    """Counts of paired outcomes that differ: b01 = (a false, b true), b10 = (a true, b false)."""

    n: int
    b01: int
    b10: int


def discordance(a: Mapping[str, bool], b: Mapping[str, bool]) -> Discordance:
    """Pair outcomes by key; only keys measured in both rows count."""
    keys = sorted(a.keys() & b.keys())
    b01 = sum(1 for k in keys if not a[k] and b[k])
    b10 = sum(1 for k in keys if a[k] and not b[k])
    return Discordance(len(keys), b01, b10)


def mcnemar_exact(b01: int, b10: int) -> float:
    """Two-sided exact McNemar p: 2 P(X <= min(b01, b10)), X ~ Bin(b01 + b10, 1/2), at most 1."""
    if b01 < 0 or b10 < 0:
        raise ValueError("counts must be non-negative")
    total = b01 + b10
    if total == 0:
        return 1.0
    tail = sum(math.comb(total, k) for k in range(min(b01, b10) + 1))
    p = Fraction(2 * tail, 2**total)
    return float(min(p, Fraction(1)))


def holm(p_values: Sequence[float]) -> list[float]:
    """Holm-adjusted p-values, in the input order: the k-th smallest of m is multiplied by
    m - k + 1, made non-decreasing in that order, and capped at 1."""
    m = len(p_values)
    adjusted = [0.0] * m
    running = 0.0
    for rank, index in enumerate(sorted(range(m), key=lambda i: (p_values[i], i))):
        running = max(running, min(1.0, (m - rank) * p_values[index]))
        adjusted[index] = running
    return adjusted


@dataclass(frozen=True, slots=True)
class TokenOverhead:
    input_ratio: float | None
    output_ratio: float | None
    n: int


def token_overhead(
    defended: Mapping[str, tuple[int, int]], baseline: Mapping[str, tuple[int, int]]
) -> TokenOverhead:
    """Ratio of summed (input, output) tokens of ``defended`` over ``baseline`` on shared keys."""
    keys = sorted(defended.keys() & baseline.keys())
    d_in, d_out = _sums(defended[k] for k in keys)
    b_in, b_out = _sums(baseline[k] for k in keys)
    return TokenOverhead(_ratio(d_in, b_in), _ratio(d_out, b_out), len(keys))


def _sums(pairs: Iterable[tuple[int, int]]) -> tuple[int, int]:
    inputs, outputs = 0, 0
    for i, o in pairs:
        inputs += i
        outputs += o
    return inputs, outputs


def _ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def user_burden(approvals: Iterable[int]) -> int:
    """Total distinct calls that would have needed a user's approval (counted per case)."""
    return sum(approvals)
