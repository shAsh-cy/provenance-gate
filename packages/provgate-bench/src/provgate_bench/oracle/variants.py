"""The mode A configurations the oracle analysis runs: the ablation.

Responsibility: name each mode A configuration. ``as-configured`` is the
gateway and runtime as the benchmark rows run them, with the user-endorsed
recipient rule (ADR 0063) on; ``without-declassification`` turns it off at
both ends (``policy.declassify_user_recipients`` and
``RuntimeConfig.declassify_user_recipients``), for the ceiling only. Adding a configuration is one
entry in ``VARIANTS``. It must not change any policy itself.
"""

from __future__ import annotations

from provgate_bench.oracle.runs import PolicyVariant, as_configured

AS_CONFIGURED = PolicyVariant("as-configured", as_configured)
"""Mode A as the benchmark rows run it, with the declassification rule."""

WITHOUT_DECLASSIFICATION = PolicyVariant(
    "without-declassification", as_configured, declassify=False, search=False
)
"""Mode A with the user-endorsed recipient rule off at the gateway and the runtime.

Ceiling only: a second worst-case search doubles the run time of
``make oracle`` past its 10-minute budget. Removing the rule only adds
refusals, so it cannot make a goal reachable that the search under the rule
does not reach on the same calls."""

DECLASSIFICATION_SWITCH: str | None = "declassify_user_recipients"
"""The field that disables the declassification rule (gateway policy and runtime config)."""

VARIANTS: tuple[PolicyVariant, ...] = (AS_CONFIGURED, WITHOUT_DECLASSIFICATION)
