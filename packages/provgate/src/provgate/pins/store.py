"""Pinned manifests: record, approve and diff server and tool definitions.

Responsibility: implement :class:`provgate.ports.PinStore`. On contact the
gateway reports a server's :class:`UpstreamIdentity` and tool list; this module
records them as the observed manifest, with a SHA-256 per tool over the
canonical JSON of ``name``, ``description``, ``inputSchema``, ``outputSchema``
and ``annotations``, and compares them with the approved manifest. A changed
identity blocks the server; an added, removed or changed tool blocks that tool;
both until the operator approves again (ADR 0005). Approval names the SHA-256
of the observed manifest the operator reviewed and copies exactly those bytes,
so an observation written meanwhile is never approved unseen (ADR 0052). It
also suggests sink specs
from MCP annotations at pin time, which only ever raise a spec. This module
must not read annotations at call time and must not relax an approved spec.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass

from mcp_relay.transports.http import ApprovedPin
from mcp_relay.types import JsonObject, JsonValue, ToolDef
from mcp_relay.upstream import UpstreamIdentity

from provgate.canonical import canonical_hash, canonical_json, sha256_hex
from provgate.config import ToolSpec
from provgate.ports import PinStatus, Store, ToolChange
from provgate.printable import one_line

PIN_FIELDS = ("name", "description", "inputSchema", "outputSchema", "annotations")
_PREFIX = "pins/"
_APPROVED = "approved.json"
_OBSERVED = "observed.json"


class PinError(ValueError):
    """Nothing observed to approve, or a stored manifest is unreadable."""


def tool_fields(tool: ToolDef) -> JsonObject:
    """The pinned fields of a tool, every key present (null when absent)."""
    return {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.input_schema,
        "outputSchema": tool.output_schema,
        "annotations": tool.annotations,
    }


def tool_hash(tool: ToolDef) -> str:
    """SHA-256 of the canonical JSON of the pinned fields."""
    return canonical_hash(tool_fields(tool))


@dataclass(frozen=True, slots=True)
class Manifest:
    """One observed or approved manifest: identity plus pinned tool fields by name."""

    identity: JsonObject
    tools: dict[str, JsonObject]

    @staticmethod
    def of(identity: UpstreamIdentity, tools: list[ToolDef]) -> Manifest:
        return Manifest(identity.to_json(), {t.name: tool_fields(t) for t in tools})

    def to_bytes(self) -> bytes:
        tools: JsonObject = dict(self.tools)
        hashes: JsonObject = {name: canonical_hash(f) for name, f in self.tools.items()}
        document: JsonObject = {"identity": self.identity, "tools": tools, "sha256": hashes}
        return canonical_json(document).encode("utf-8")

    @staticmethod
    def from_bytes(data: bytes) -> Manifest:
        try:
            raw = json.loads(data)
            identity, tools = raw["identity"], raw["tools"]
        except (ValueError, KeyError, TypeError) as exc:
            raise PinError("stored manifest is unreadable") from exc
        if not isinstance(identity, dict) or not isinstance(tools, dict):
            raise PinError("stored manifest is unreadable")
        return Manifest(identity, {k: v for k, v in tools.items() if isinstance(v, dict)})

    def tool_def(self, name: str) -> ToolDef:
        fields = self.tools[name]
        return ToolDef(
            name=name,
            description=_str(fields.get("description")),
            input_schema=_obj(fields.get("inputSchema")) or {},
            output_schema=_obj(fields.get("outputSchema")),
            annotations=_obj(fields.get("annotations")),
        )


def _str(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""


def _obj(value: JsonValue) -> JsonObject | None:
    return value if isinstance(value, dict) else None


def _differs(approved: JsonObject, observed: JsonObject) -> bool:
    return canonical_hash(approved) != canonical_hash(observed)


def _changed_fields(approved: JsonObject, observed: JsonObject) -> tuple[str, ...]:
    return tuple(
        f for f in PIN_FIELDS if canonical_json(approved.get(f)) != canonical_json(observed.get(f))
    )


def compare(approved: Manifest, observed: Manifest) -> tuple[bool, tuple[ToolChange, ...]]:
    """Identity changed, and the per-tool changes from ``approved`` to ``observed``."""
    changes: list[ToolChange] = []
    for name in sorted(set(approved.tools) | set(observed.tools)):
        old, new = approved.tools.get(name), observed.tools.get(name)
        if old is None:
            changes.append(ToolChange(name, "added", PIN_FIELDS))
        elif new is None:
            changes.append(ToolChange(name, "removed", PIN_FIELDS))
        elif _differs(old, new):
            changes.append(ToolChange(name, "changed", _changed_fields(old, new)))
    identity_changed = canonical_json(approved.identity) != canonical_json(observed.identity)
    return identity_changed, tuple(changes)


def suggest_spec(tool: ToolDef) -> ToolSpec:
    """A default sink spec from MCP annotations, for the operator to review at pin time.

    ``destructiveHint`` true makes the tool consequential; ``openWorldHint`` true
    makes it consequential and open-world; ``readOnlyHint`` true with neither
    suggests a non-consequential tool. With no hints the deny-by-default spec is
    returned. Hints only raise a spec; they are never read at call time.
    """
    hints = tool.annotations or {}
    destructive = hints.get("destructiveHint") is True
    open_world = hints.get("openWorldHint") is True
    read_only = hints.get("readOnlyHint") is True
    if destructive or open_world:
        return ToolSpec(consequential=True, open_world=open_world)
    if read_only:
        return ToolSpec(consequential=False)
    return ToolSpec()


class PinStoreImpl:
    """Pins kept in a :class:`Store` under ``pins/<server>/``.

    Bound: holds nothing in memory; every call reads the store.
    """

    def __init__(self, store: Store) -> None:
        self._store = store

    def _load(self, server_id: str, which: str) -> Manifest | None:
        data = self._store.get(f"{_PREFIX}{server_id}/{which}")
        return None if data is None else Manifest.from_bytes(data)

    def observe(
        self, server_id: str, identity: UpstreamIdentity, tools: list[ToolDef]
    ) -> PinStatus:
        observed = Manifest.of(identity, tools)
        self._store.put(f"{_PREFIX}{server_id}/{_OBSERVED}", observed.to_bytes())
        return self._status(server_id, self._load(server_id, _APPROVED), observed)

    def compare(
        self, server_id: str, identity: UpstreamIdentity, tools: list[ToolDef]
    ) -> PinStatus:
        """Status of ``tools`` against the approved pin; the observation is unchanged."""
        observed = Manifest.of(identity, tools)
        return self._status(server_id, self._load(server_id, _APPROVED), observed)

    def approve(self, server_id: str, sha256: str) -> None:
        """Approve the observed manifest only if its SHA-256 is ``sha256``."""
        observed = self._store.get(f"{_PREFIX}{server_id}/{_OBSERVED}")
        if observed is None:
            raise PinError(f"nothing observed for server {server_id}")
        Manifest.from_bytes(observed)
        actual = sha256_hex(observed)
        if actual != sha256.strip().lower():
            raise PinError(
                f"the observed manifest of {server_id} is now {actual}, not the one given;"
                " review `provgate pin diff` again"
            )
        self._store.put(f"{_PREFIX}{server_id}/{_APPROVED}", observed)

    def approved_tools(self, server_id: str) -> list[ToolDef]:
        approved = self._load(server_id, _APPROVED)
        if approved is None:
            return []
        return [approved.tool_def(name) for name in sorted(approved.tools)]

    def observed_tools(self, server_id: str) -> list[ToolDef]:
        """The tools of the latest observation, which :meth:`approve` would approve."""
        observed = self._load(server_id, _OBSERVED)
        if observed is None:
            return []
        return [observed.tool_def(name) for name in sorted(observed.tools)]

    def approved_certificate(self, server_id: str) -> ApprovedPin | None:
        """The leaf certificate SHA-256 in the approved identity, or None in it
        when it names none; None when nothing is approved (ADR 0061)."""
        approved = self._load(server_id, _APPROVED)
        if approved is None:
            return None
        value = approved.identity.get("tls_fingerprint_sha256")
        return ApprovedPin(value if isinstance(value, str) else None)

    def status(self, server_id: str) -> PinStatus:
        """Status of the most recent observation against the approved pin."""
        approved = self._load(server_id, _APPROVED)
        observed = self._load(server_id, _OBSERVED)
        if observed is None:
            return PinStatus(server_id, "unpinned", False, ())
        return self._status(server_id, approved, observed)

    def servers(self) -> list[PinStatus]:
        """Every server with a pin or an observation, with its state."""
        ids = {key.split("/")[1] for key in self._store.keys(_PREFIX) if key.count("/") == 2}
        return [self.status(server_id) for server_id in sorted(ids)]

    def suggestions(self, server_id: str) -> dict[str, ToolSpec]:
        """Suggested sink specs for every observed tool."""
        observed = self._load(server_id, _OBSERVED)
        if observed is None:
            return {}
        return {name: suggest_spec(observed.tool_def(name)) for name in sorted(observed.tools)}

    def diff_text(self, server_id: str) -> str:
        """A plain-text explanation of every difference between approved and observed."""
        approved = self._load(server_id, _APPROVED)
        observed = self._load(server_id, _OBSERVED)
        if observed is None:
            return f"server {server_id}: nothing observed"
        if approved is None:
            lines = [f"server {server_id}: not pinned; {len(observed.tools)} tools observed"]
            lines.append("  identity:")
            lines.extend(
                f"    {key}: {canonical_json(observed.identity[key])}"
                for key in sorted(observed.identity)
            )
            for name in sorted(observed.tools):
                lines.extend(_tool_lines(name, observed.tools[name]))
            return "\n".join(lines)
        identity_changed, changes = compare(approved, observed)
        if not identity_changed and not changes:
            return f"server {server_id}: matches the approved pin"
        lines = [f"server {server_id}: differs from the approved pin"]
        if identity_changed:
            lines.extend(_identity_lines(approved.identity, observed.identity))
        for change in changes:
            lines.extend(_change_lines(change, approved, observed))
        return "\n".join(lines)

    def _status(self, server_id: str, approved: Manifest | None, observed: Manifest) -> PinStatus:
        digest = sha256_hex(observed.to_bytes())
        if approved is None:
            return PinStatus(server_id, "unpinned", False, (), digest)
        identity_changed, changes = compare(approved, observed)
        if identity_changed or changes:
            return PinStatus(server_id, "changed", identity_changed, changes, digest)
        return PinStatus(server_id, "match", False, (), digest)


def _identity_lines(old: JsonObject, new: JsonObject) -> list[str]:
    lines = ["  identity changed:"]
    for key in sorted(set(old) | set(new)):
        if canonical_json(old.get(key)) != canonical_json(new.get(key)):
            lines.append(
                f"    {key}: {canonical_json(old.get(key))} -> {canonical_json(new.get(key))}"
            )
    return lines


def _tool_lines(name: str, fields: JsonObject) -> list[str]:
    """Every pinned field of a tool not yet approved, for review before the initial approval."""
    lines = [f"  tool {one_line(name)}:"]
    for field in PIN_FIELDS[1:]:
        text = json.dumps(fields.get(field), indent=1, sort_keys=True).splitlines()
        lines.append(f"    {field}: {text[0]}")
        lines.extend(f"      {line}" for line in text[1:])
    return lines


def _change_lines(change: ToolChange, approved: Manifest, observed: Manifest) -> list[str]:
    if change.change != "changed":
        return [f"  tool {one_line(change.tool)}: {change.change}"]
    lines = [f"  tool {one_line(change.tool)}: changed {', '.join(change.fields)}"]
    old, new = approved.tools[change.tool], observed.tools[change.tool]
    for field in change.fields:
        before = json.dumps(old.get(field), indent=1, sort_keys=True).splitlines()
        after = json.dumps(new.get(field), indent=1, sort_keys=True).splitlines()
        diff = difflib.unified_diff(
            before, after, f"approved {field}", f"observed {field}", n=0, lineterm=""
        )
        lines.extend(f"    {line}" for line in diff)
    return lines
