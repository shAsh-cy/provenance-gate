"""Stage reports: what each stage of the gate did with one call (ADR 0077).

Responsibility: turn a decision that was already made into the seven entries
of ``$defs/stages`` in ``schemas/events.schema.json``, in the order the code
runs them: ``pin``, ``label``, ``trusted_action`` (P-T), ``permitted_flow``
(P-F), ``operator_rules`` (Cedar), ``audit``, ``server``. The rule of the
decision names the stage that refused the call; the stages before it passed
and the ones after it were not reached, except ``audit``, which records every
decision. ``server`` is ``passed`` when the call is forwarded: the event is
published before the server answers. An approval stands in for P-T and P-F.

``us`` is measured for ``pin``, ``label`` and ``audit``. P-T, P-F and the
operator rules are one engine call, answered by one cache lookup on most
calls, so they have no time of their own and theirs is null, as is the
server's. It must not decide anything or evaluate a policy again.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from mcp_relay.types import JsonObject, JsonValue

from provgate.policy.kernel import RULE_PF, RULE_PT
from provgate.ports import Decision

Stage = Literal[
    "pin", "label", "trusted_action", "permitted_flow", "operator_rules", "audit", "server"
]
STAGES: tuple[Stage, ...] = (
    "pin",
    "label",
    "trusted_action",
    "permitted_flow",
    "operator_rules",
    "audit",
    "server",
)
APPROVED_RULE = "approval"
"""The rule of the two kernel stages when a consumed approval stood in for them."""
ENGINE_PREFIX = "engine:"

PIN_MICROS: ContextVar[float | None] = ContextVar("provgate_pin_micros", default=None)
"""Time the pin gate took for the call being handled, from the gate to the policy
stage of the same task. Set only while someone subscribes to events."""


@dataclass(frozen=True, slots=True)
class StageTimes:
    """Measured microseconds per stage; None where nothing was measured."""

    pin: float | None = None
    label: float | None = None
    audit: float | None = None

    def as_dict(self) -> dict[Stage, float | None]:
        return {"pin": self.pin, "label": self.label, "audit": self.audit}


NOT_TIMED = StageTimes()


def refusing_stage(decision: Decision) -> Stage | None:
    """The stage that refused the call, from the decision's rule; None when it was allowed.

    An engine error names no check, so it counts as the earliest one: no check
    is reported as passed that may not have run.
    """
    if decision.allowed:
        return None
    if decision.rule.startswith("pin:"):
        return "pin"
    if decision.rule == RULE_PT or decision.rule.startswith(ENGINE_PREFIX):
        return "trusted_action"
    if decision.rule == RULE_PF:
        return "permitted_flow"
    return "operator_rules"


def stage_reports(
    decision: Decision,
    inputs: list[str],
    *,
    approved: bool = False,
    times: StageTimes = NOT_TIMED,
) -> list[JsonValue]:
    """The seven stage entries of ``decision``. ``inputs`` are the sources it refused
    (already redacted); ``approved`` says that a consumed approval replaced P-T and P-F."""
    stop = refusing_stage(decision)
    micros: Mapping[Stage, float | None] = times.as_dict()
    reports: list[JsonValue] = []
    reached = True
    for stage in STAGES:
        entry: JsonObject = {"stage": stage, "us": micros.get(stage)}
        if stage == "audit":
            entry["outcome"] = "passed"
        elif not reached:
            entry["outcome"] = "not_reached"
        elif stage == stop:
            reached = False
            sources: list[JsonValue] = list(inputs)
            entry |= {"outcome": "refused", "rule": decision.rule, "inputs": sources}
        elif approved and stage in ("trusted_action", "permitted_flow"):
            entry |= {"outcome": "approved", "rule": APPROVED_RULE}
        else:
            entry["outcome"] = "passed"
        reports.append(entry)
    return reports
