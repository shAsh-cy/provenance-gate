"""Hypothesis strategies for labels, label maps and JSON results.

Responsibility: shared generators for property tests in every package. Imported
only by tests (Hypothesis is a development dependency); production code must
never import this module.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from hypothesis import strategies as st

from provgate.config import ArgRole, ToolSpec
from provgate.jsonpath import Path
from provgate.labelmap import LabelMap
from provgate.labels import ANY, Confidentiality, Integrity, Label, Readers

PRINCIPALS = ("alice", "bob", "carol", "mallory", "bank.example", "mail.example")

integrities = st.sampled_from(list(Integrity))
confidentialities = st.sampled_from(list(Confidentiality))
readers = st.one_of(
    st.just(ANY),
    st.frozensets(st.sampled_from(PRINCIPALS), max_size=len(PRINCIPALS)).map(Readers),
)
labels = st.builds(Label, integrities, confidentialities, readers)

_names = st.sampled_from(["content", "structuredContent", "text", "body", "to", "items", "a-b"])
segments = st.one_of(_names, st.integers(min_value=0, max_value=3))
paths: st.SearchStrategy[Path] = st.lists(segments, max_size=4).map(tuple)


@st.composite
def label_maps(draw: st.DrawFn) -> LabelMap:
    root = draw(labels)
    extra = draw(st.dictionaries(paths.filter(bool), labels, max_size=5))
    entries = {(): root, **extra}
    return LabelMap(tuple(sorted(entries.items(), key=lambda kv: (len(kv[0]), str(kv[0])))))


def arg_roles(names: Sequence[str]) -> st.SearchStrategy[dict[str, ArgRole]]:
    """Roles for some of ``names``, none of which may be a recipient argument: declared
    content, declared authority, or not declared (which means authority, ADR 0076)."""
    roles: st.SearchStrategy[ArgRole] = st.sampled_from(["content", "content", "authority"])
    return st.dictionaries(st.sampled_from(list(names)), roles, max_size=len(names))


def _with_audience(fields: dict[str, Any]) -> ToolSpec:
    known = fields["recipient_args"] or fields["open_world"] or not fields["consequential"]
    if not known:
        roles = {n: role for n, role in fields["arg_roles"].items() if role != "content"}
        fields = {**fields, "arg_roles": roles}
    return ToolSpec(**fields)


def tool_specs(**fields: st.SearchStrategy[Any]) -> st.SearchStrategy[ToolSpec]:
    """Specs from strategies for ``consequential``, ``recipient_args``, ``open_world``,
    ``arg_roles`` and any other field. A drawn ``content`` role is left out where the config
    refuses it: a consequential tool that does not say who reads the call (ADR 0076)."""
    return st.fixed_dictionaries(fields).map(_with_audience)


json_scalars = st.one_of(
    st.none(), st.booleans(), st.integers(-(2**31), 2**31), st.text(max_size=20)
)
json_values = st.recursive(
    json_scalars,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4), st.dictionaries(st.text(max_size=8), inner, max_size=4)
    ),
    max_leaves=12,
)
