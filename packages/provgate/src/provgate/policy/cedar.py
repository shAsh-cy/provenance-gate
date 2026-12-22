"""The Cedar operator-policy layer.

Responsibility: load ``schema.cedarschema`` and every ``*.cedar`` file in the
policy directory once, validate them against the schema, and answer whether
operator policy permits a call. Requests are built from a
:class:`PolicyRequest` (labels reach Cedar as small integers; see the schema).
A decision names the ``@id`` of the deciding policy: at load time every policy
is re-keyed by its ``@id`` annotation (cedarpy otherwise reports positional
ids such as ``policy0``), so Cedar's diagnostics carry the ``@id`` directly. A
forbid annotated ``@approval("required")`` yields APPROVAL_REQUIRED instead of
DENIED_POLICY. ``reads_recipients`` says whether any policy mentions
``recipients``, so the decision cache knows whether recipient values, not only
their classes, can change a decision (ADR 0071). This module must not run the
lattice checks (the kernel does; ``authority_integrity`` is the kernel's
reading of which inputs P-T asks to be trusted) and must not parse policy text after startup.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import cedarpy

from provgate.errors import ErrorCode
from provgate.labels import Label
from provgate.policy.kernel import authority_integrity
from provgate.ports import Decision, PolicyRequest

SCHEMA_FILE = "schema.cedarschema"
APPROVAL_ANNOTATION = "approval"
APPROVAL_REQUIRED = "required"
RULE_DEFAULT_DENY = "cedar:default-deny"
RULE_ERROR = "cedar:error"
RECIPIENTS_ATTR = "recipients"
CONTEXT_ATTRIBUTES = (
    "mode",
    "integrity",
    "authority_integrity",
    "confidentiality",
    "readers_any",
    "recipients",
    "approved",
)
"""Every attribute :func:`_context` sends. The operator's schema must declare each."""


class CedarLoadError(ValueError):
    """The policy directory is missing, malformed, or fails schema validation."""


class OperatorPolicy(Protocol):
    """Operator rules evaluated after the kernel allows a call."""

    def decide(self, request: PolicyRequest) -> Decision: ...

    def decide_approved(self, request: PolicyRequest) -> Decision: ...


@dataclass(frozen=True, slots=True)
class LoadedPolicies:
    """Parsed handles plus the ids of approval forbids. Built once at startup."""

    policy_set: cedarpy.PolicySet
    schema: cedarpy.Schema
    approval_ids: frozenset[str]
    policy_ids: tuple[str, ...]
    reads_recipients: bool = True
    """True when some policy's text mentions ``recipients`` (conservative: any mention)."""


def _undeclared(schema: cedarpy.Schema) -> list[str]:
    """Context attributes this gateway sends that ``schema`` does not declare."""
    rule = 'permit (principal, action == Action::"call", resource) when {{ {0} == {0} }};'
    return [
        name
        for name in CONTEXT_ATTRIBUTES
        if not cedarpy.validate_policies(rule.format(f"context.{name}"), schema).validation_passed
    ]


def check_policy_dir(directory: Path) -> str | None:
    """One sentence saying why the gateway cannot start with this policy directory, or
    None when it can. ``provgate doctor`` and startup ask the same question."""
    try:
        load_policies(directory)
    except CedarLoadError as exc:
        return str(exc)
    return None


def _rekey(text: str, source: str) -> dict[str, dict[str, object]]:
    est = json.loads(cedarpy.policies_to_json_str(text))
    if est.get("templates"):
        raise CedarLoadError(f"{source}: templates are not supported")
    out: dict[str, dict[str, object]] = {}
    for policy in est["staticPolicies"].values():
        policy_id = policy.get("annotations", {}).get("id")
        if not isinstance(policy_id, str) or not policy_id:
            raise CedarLoadError(f"{source}: every policy needs an @id annotation")
        if policy_id in out:
            raise CedarLoadError(f"{source}: duplicate @id {policy_id}")
        out[policy_id] = policy
    return out


def _validate(text: str, schema: cedarpy.Schema, source: str) -> None:
    result = cedarpy.validate_policies(text, schema)
    if not result.validation_passed:
        errors = "; ".join(str(e) for e in result.errors)
        raise CedarLoadError(f"{source}: {errors}")


def load_policies(directory: Path) -> LoadedPolicies:
    """Parse and validate the schema and every ``*.cedar`` file in ``directory``."""
    try:
        schema = cedarpy.Schema.from_str((directory / SCHEMA_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CedarLoadError(f"cannot load {directory / SCHEMA_FILE}: {exc}") from exc
    missing = _undeclared(schema)
    if missing:
        # Without this check every call would be refused with cedar:error.
        raise CedarLoadError(
            f"{directory / SCHEMA_FILE} is from another version of provgate: it does not declare "
            f"context.{missing[0]}, which every call sends, so replace it with the "
            f"{SCHEMA_FILE} of this version"
        )
    merged: dict[str, dict[str, object]] = {}
    for path in sorted(directory.glob("*.cedar")):
        text = path.read_text(encoding="utf-8")
        _validate(text, schema, path.name)
        for policy_id, policy in _rekey(text, path.name).items():
            if policy_id in merged:
                raise CedarLoadError(f"{path.name}: @id {policy_id} defined twice")
            merged[policy_id] = policy
    if not merged:
        raise CedarLoadError("no *.cedar policies found")
    est = {"staticPolicies": merged, "templates": {}, "templateLinks": []}
    approval = frozenset(
        pid for pid, p in merged.items() if _annotation(p, APPROVAL_ANNOTATION) == APPROVAL_REQUIRED
    )
    return LoadedPolicies(
        policy_set=cedarpy.PolicySet.from_json_str(json.dumps(est)),
        schema=schema,
        approval_ids=approval,
        policy_ids=tuple(sorted(merged)),
        reads_recipients=any(RECIPIENTS_ATTR in json.dumps(p) for p in merged.values()),
    )


def _annotation(policy: dict[str, object], name: str) -> object:
    annotations = policy.get("annotations")
    return annotations.get(name) if isinstance(annotations, dict) else None


def _context(
    request: PolicyRequest, mode: str, approved: bool
) -> dict[str, str | int | bool | list[str]]:
    joined = Label.join_all([request.control_label, *(a.label for a in request.arg_labels)])
    return {
        "mode": mode,
        "integrity": int(joined.integrity),
        "authority_integrity": int(
            authority_integrity(request, "pc" if mode == "A" else "context")
        ),
        "confidentiality": int(joined.confidentiality),
        "readers_any": joined.readers.is_any,
        "recipients": sorted(set(request.recipients)),
        "approved": approved,
    }


class CedarLayer:
    """Operator policy over pre-parsed Cedar handles.

    Bound: holds the parsed policy set and schema only; no per-call state.
    """

    def __init__(self, policies: LoadedPolicies, mode: Literal["A", "B"]) -> None:
        self._policies = policies
        self._mode = mode

    @staticmethod
    def from_dir(directory: Path, mode: Literal["A", "B"]) -> CedarLayer:
        return CedarLayer(load_policies(directory), mode)

    @property
    def policy_ids(self) -> tuple[str, ...]:
        return self._policies.policy_ids

    @property
    def reads_recipients(self) -> bool:
        return self._policies.reads_recipients

    def decide(self, request: PolicyRequest) -> Decision:
        """Decide a call that carries no approval."""
        return self._evaluate(request, approved=False)

    def decide_approved(self, request: PolicyRequest) -> Decision:
        """Decide a call that carries a matching approval (``context.approved``)."""
        return self._evaluate(request, approved=True)

    def _evaluate(self, request: PolicyRequest, *, approved: bool) -> Decision:
        server, tool = request.server_id, request.tool
        resource = {"type": "Tool", "id": f"{server}/{tool}"}
        entities: list[dict[str, object]] = [
            {
                "uid": resource,
                "attrs": {
                    "server": server,
                    "name": tool,
                    "consequential": request.spec.consequential,
                    "open_world": request.spec.open_world,
                },
                "parents": [{"type": "Server", "id": server}],
            },
            {"uid": {"type": "Server", "id": server}, "attrs": {}, "parents": []},
            {"uid": {"type": "Principal", "id": request.principal}, "attrs": {}, "parents": []},
        ]
        cedar_request = {
            "principal": {"type": "Principal", "id": request.principal},
            "action": {"type": "Action", "id": "call"},
            "resource": resource,
            "context": _context(request, self._mode, approved),
        }
        result = cedarpy.is_authorized(
            cedar_request, self._policies.policy_set, entities, self._policies.schema
        )
        return self._to_decision(result)

    def _to_decision(self, result: cedarpy.AuthzResult) -> Decision:
        reasons = sorted(str(r) for r in result.diagnostics.reasons)
        if result.diagnostics.errors:
            return Decision(False, RULE_ERROR, ErrorCode.DENIED_POLICY)
        if result.allowed:
            return Decision(True, f"cedar:{reasons[0]}" if reasons else RULE_DEFAULT_DENY)
        if not reasons:
            return Decision(False, RULE_DEFAULT_DENY, ErrorCode.DENIED_POLICY)
        hard = [r for r in reasons if r not in self._policies.approval_ids]
        if hard:
            return Decision(False, f"cedar:{hard[0]}", ErrorCode.DENIED_POLICY)
        return Decision(False, f"cedar:{reasons[0]}", ErrorCode.APPROVAL_REQUIRED)
