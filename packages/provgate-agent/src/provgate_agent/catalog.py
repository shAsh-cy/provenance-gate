"""The approved tools a plan may call, compiled once.

Responsibility: pair each approved tool signature (from the operator's pin)
with its sink spec and a compiled validator for its ``inputSchema``, and expose
the static label a result of the tool has at least (from the spec). A tool
without a spec gets the gateway default: consequential, untrusted output. This
module must not perform I/O and must not decide whether a call is allowed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from mcp_relay.types import ToolDef
from provgate.config import ToolSpec
from provgate.jsonpath import Path
from provgate.labelmap import LabelMap
from provgate.labels import Integrity, Label
from provgate.policy.kernel import CompiledSink, compile_sink

from provgate_agent.schema_check import SchemaValidator

STRUCTURED: Path = ("structuredContent",)
CONTENT: Path = ("content",)


@dataclass(frozen=True, slots=True, eq=False)
class ToolEntry:
    definition: ToolDef
    spec: ToolSpec
    validator: SchemaValidator
    spec_labels: LabelMap
    """Labels the gateway applies by spec: a lower bound on any result's labels."""
    sink: CompiledSink
    """The spec compiled by the gateway kernel, for the runtime's P-T and P-F pre-check."""

    @property
    def name(self) -> str:
        return self.definition.name

    @property
    def required_integrity(self) -> Integrity:
        return Integrity.from_wire(self.spec.required_integrity)

    @property
    def result_base(self) -> Path:
        """Where a ref into this tool's result is rooted: structured content or text."""
        return STRUCTURED if self.definition.output_schema is not None else CONTENT

    def static_label(self, path: Path) -> Label:
        """Least restrictive label the node at ``path`` (under the result base) can have."""
        return self.spec_labels.own_at((*self.result_base, *path))


class ToolCatalog:
    """Approved tools by name."""

    def __init__(self, signatures: Sequence[ToolDef], specs: Mapping[str, ToolSpec]) -> None:
        self._entries = {
            sig.name: _entry(sig, specs.get(sig.name, ToolSpec())) for sig in signatures
        }

    def get(self, name: str) -> ToolEntry | None:
        return self._entries.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def entries(self) -> tuple[ToolEntry, ...]:
        return tuple(self._entries[n] for n in self.names())


def _entry(signature: ToolDef, spec: ToolSpec) -> ToolEntry:
    paths = {path: label.to_label() for path, label in spec.result_paths.items()}
    return ToolEntry(
        definition=signature,
        spec=spec,
        validator=SchemaValidator.checked(signature.input_schema),
        spec_labels=LabelMap.from_strings(paths, spec.result.to_label()),
        sink=compile_sink(spec),
    )
