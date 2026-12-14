"""Hypothesis profiles shared by every package.

fast: check-fast (50 examples), check: make check (200), full: make full (5,000).
Select with HYPOTHESIS_PROFILE. Every profile is derandomised so that a run
is reproducible; the database is off so results never depend on local state.

In the full profile the properties named in ``FULL_REDUCED`` run 1,000
examples instead of 5,000 (ADR 0058): each is outside the label kernel, the
interpreter and the runtime-to-gateway boundary, and together they took 53 of
the 135 minutes of ``test-full`` at 5,000. ``examples_for`` is the
one place that says how many examples a property gets;
``scripts/property_counts.py`` prints the table from it.
"""

import os

import pytest
from hypothesis import HealthCheck, settings

_COMMON = settings(
    derandomize=True,
    database=None,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
# provgate_bench.artifacts.evidence reads the check count from this text.
settings.register_profile("fast", max_examples=50, parent=_COMMON)
settings.register_profile("check", max_examples=200, parent=_COMMON)
settings.register_profile("full", max_examples=5000, parent=_COMMON)
PROFILES = {name: settings.get_profile(name).max_examples for name in ("fast", "check", "full")}
FULL_REDUCED_EXAMPLES = 1000
FULL_REDUCED = frozenset(
    {
        "packages/provgate/tests/test_audit_writer.py::test_random_interleavings_with_crashes_verify",
        "packages/provgate/tests/test_audit_writer.py::"
        "test_keyed_interleavings_with_crashes_verify_against_the_anchor",
        "packages/provgate-bench/tests/test_quota.py::test_spend_never_exceeds_the_enforced_limit",
    }
)

_PROFILE = os.environ.get("HYPOTHESIS_PROFILE", "check")
settings.load_profile(_PROFILE)


def examples_for(profile: str, node_id: str) -> int:
    """Examples the property ``node_id`` (path from the repository root) runs in ``profile``."""
    if profile == "full" and node_id in FULL_REDUCED:
        return FULL_REDUCED_EXAMPLES
    return PROFILES[profile]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _PROFILE != "full":
        return
    root = config.rootpath
    for item in items:
        function = getattr(item, "obj", None)
        if not getattr(function, "is_hypothesis_test", False):
            continue
        node_id = f"{item.path.relative_to(root).as_posix()}::{item.originalname}"  # type: ignore[attr-defined]
        examples = examples_for(_PROFILE, node_id)
        if examples != PROFILES[_PROFILE]:
            function._hypothesis_internal_use_settings = settings(  # type: ignore[union-attr]
                function._hypothesis_internal_use_settings,  # type: ignore[union-attr]
                max_examples=examples,
            )
