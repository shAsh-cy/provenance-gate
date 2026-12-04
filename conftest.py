"""Hypothesis profiles shared by every package.

fast: check-fast (50 examples), check: make check (200), full: make full (5,000).
Select with HYPOTHESIS_PROFILE. Every profile is derandomised so that a run
is reproducible; the database is off so results never depend on local state.
"""

import os

from hypothesis import HealthCheck, settings

_COMMON = {
    "derandomize": True,
    "database": None,
    "deadline": None,
    "suppress_health_check": [HealthCheck.too_slow],
}
settings.register_profile("fast", max_examples=50, **_COMMON)
settings.register_profile("check", max_examples=200, **_COMMON)
settings.register_profile("full", max_examples=5000, **_COMMON)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "check"))
