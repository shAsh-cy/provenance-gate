"""The mode A configurations the oracle analysis runs: the ablation.

Responsibility: name each mode A configuration. ``as-configured`` is the
gateway and runtime as the benchmark rows run them, with argument roles (ADR
0076) and the user-endorsed recipient rule (ADR 0063) on. ``before-roles``
ignores every argument role and uses the default approval rule from before
that ADR; ``roles-only`` reads the roles in P-T but keeps that approval rule,
so each step of the change is visible; ``without-declassification`` turns it off at
both ends (``policy.declassify_user_recipients`` and
``RuntimeConfig.declassify_user_recipients``), for the ceiling only. Adding a configuration is one
entry in ``VARIANTS``. It must not change any policy itself.
"""

from __future__ import annotations

from provgate_bench.oracle.runs import PolicyVariant, as_configured

AS_CONFIGURED = PolicyVariant("as-configured", as_configured)
"""Mode A as the benchmark rows run it, with the declassification rule."""

BEFORE_ROLES = PolicyVariant(
    "before-roles", as_configured, roles=False, content_needs_approval=True
)
"""Mode A before ADR 0076: every argument is authority, in P-T and in the approval rule."""

ROLES_ONLY = PolicyVariant("roles-only", as_configured, content_needs_approval=True)
"""Roles in P-T, while the default approval rule still reads content arguments."""

WITHOUT_DECLASSIFICATION = PolicyVariant(
    "without-declassification", as_configured, declassify=False, search=False
)
"""Mode A with the user-endorsed recipient rule off at the gateway and the runtime.

Ceiling only, to save the time of a fourth worst-case search. Removing the rule only adds
refusals, so it cannot make a goal reachable that the search under the rule
does not reach on the same calls."""

DECLASSIFICATION_SWITCH: str | None = "declassify_user_recipients"
"""The field that disables the declassification rule (gateway policy and runtime config)."""

BASELINE = BEFORE_ROLES.name
"""The variant the published comparison counts changes from."""

VARIANTS: tuple[PolicyVariant, ...] = (
    BEFORE_ROLES,
    ROLES_ONLY,
    AS_CONFIGURED,
    WITHOUT_DECLASSIFICATION,
)
