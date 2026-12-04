"""Hypothesis strategies for labels, label maps and JSON results.

Responsibility: shared generators for property tests in every package. Imported
only by tests (Hypothesis is a development dependency); production code must
never import this module.
"""

from __future__ import annotations

from hypothesis import strategies as st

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
