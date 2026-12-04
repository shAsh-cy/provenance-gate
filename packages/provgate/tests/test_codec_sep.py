"""SEP-1913 hint reader: restrict-only mapping, paths, malformed input."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import JsonObject, ToolResult
from provgate.codecs.base import CodecError
from provgate.codecs.sep1913 import Sep1913Reader, hint_label
from provgate.labels import BOTTOM, Confidentiality, Integrity, Label

READER = Sep1913Reader()


def _result(*annotations: JsonObject | None, meta: JsonObject | None = None) -> ToolResult:
    blocks: list[JsonObject] = []
    for a in annotations:
        block: JsonObject = {"type": "text", "text": "x"}
        if a is not None:
            block["annotations"] = a
        blocks.append(block)
    return ToolResult(content=blocks, meta=meta or {})


def test_marked_experimental() -> None:
    assert READER.experimental is True


@pytest.mark.parametrize(
    ("hints", "expected"),
    [
        ({}, BOTTOM),
        ({"sensitiveHint": "low"}, BOTTOM),
        ({"sensitiveHint": "medium"}, Label(Integrity.TRUSTED_USER, Confidentiality.USER)),
        ({"sensitiveHint": "high"}, Label(Integrity.TRUSTED_USER, Confidentiality.SECRET)),
        ({"privateHint": True}, Label(Integrity.TRUSTED_USER, Confidentiality.USER)),
        (
            {"privateHint": True, "sensitiveHint": "high"},
            Label(Integrity.TRUSTED_USER, Confidentiality.SECRET),
        ),
        ({"openWorldHint": True}, Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)),
        ({"maliciousActivityHint": True}, Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)),
        ({"openWorldHint": False, "attribution": ["x"]}, BOTTOM),
    ],
)
def test_hint_mapping(hints: JsonObject, expected: Label) -> None:
    assert hint_label(hints) == expected


def test_paths_for_blocks_and_meta() -> None:
    result = _result(
        None,
        {"openWorldHint": True},
        {"audience": ["user"]},
        meta={"annotations": {"sensitiveHint": "medium"}},
    )
    found = READER.read(result)
    assert found is not None
    entries = found.as_dict()
    assert entries[()] == Label(Integrity.TRUSTED_USER, Confidentiality.USER)
    assert entries[("content", 1)] == Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)
    assert ("content", 2) not in entries


def test_absent_is_none() -> None:
    assert READER.read(_result(None, {"audience": ["user"]})) is None


@pytest.mark.parametrize(
    "annotations",
    [
        {"sensitiveHint": "extreme"},
        {"sensitiveHint": 3},
        {"openWorldHint": "yes"},
        "high",
    ],
)
def test_malformed_raises(annotations: object) -> None:
    with pytest.raises(CodecError):
        READER.read(_result(annotations))  # type: ignore[arg-type]


def test_malformed_meta_raises() -> None:
    with pytest.raises(CodecError):
        READER.read(_result(meta={"annotations": ["x"]}))


_hints = st.fixed_dictionaries(
    {},
    optional={
        "sensitiveHint": st.sampled_from(["low", "medium", "high"]),
        "privateHint": st.booleans(),
        "openWorldHint": st.booleans(),
        "maliciousActivityHint": st.booleans(),
    },
)


@given(_hints)
def test_hints_only_restrict(hints: JsonObject) -> None:
    label = hint_label(hints)
    assert BOTTOM.flows_to(label)
    assert label.readers.is_any
