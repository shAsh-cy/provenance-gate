"""Unit tests for scripts/property_counts.py and the reduced list in the root conftest."""

import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "property_counts", Path(__file__).resolve().parent.parent / "property_counts.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
counts = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(counts)

SOURCE = """
@given(st.integers())
def test_plain(x): ...

@settings(max_examples=7)
@given(st.integers())
def test_pinned(x): ...

def test_not_a_property(): ...
"""


def test_properties_are_found_with_their_overrides():
    assert list(counts.properties(SOURCE)) == [("test_plain", None), ("test_pinned", 7)]


def test_every_reduced_property_exists():
    """A renamed property must not silently fall back to the full count or out of the list."""
    conftest = counts._conftest()
    found = {node_id for node_id, _ in counts.rows(conftest.examples_for)}
    assert found >= conftest.FULL_REDUCED


def test_only_the_reduced_properties_run_fewer_than_5000_in_full():
    conftest = counts._conftest()
    reduced = {node_id for node_id, c in counts.rows(conftest.examples_for) if c[2] < 5000}
    assert reduced == set(conftest.FULL_REDUCED)
