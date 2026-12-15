"""fides-gateway convention codec: fixtures and round-trip properties (I11)."""

import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import JsonObject
from provgate.codecs.base import CodecError
from provgate.codecs.fides import CONF_KEY, LABELS_KEY, FidesCodec
from provgate.jsonpath import parse
from provgate.labelmap import LabelMap
from provgate.labels import ANY, Confidentiality, Integrity, Label, Readers
from provgate.testing import label_maps

FIXTURES = Path(__file__).parent / "fixtures" / "fides"
CODEC = FidesCodec()


def _label(spec: dict[str, object]) -> Label:
    readers = spec["readers"]
    return Label(
        Integrity.from_wire(str(spec["integrity"])),
        Confidentiality.from_wire(str(spec["confidentiality"])),
        ANY if readers is None else Readers(frozenset(readers)),  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("name", ["nested", "dotted_keys", "with_levels"])
def test_fixture_decodes(name: str) -> None:
    case = json.loads((FIXTURES / f"{name}.json").read_text())
    decoded = CODEC.decode(case["meta"])
    assert decoded is not None
    expected = {parse(k): _label(v) for k, v in case["expected"].items()}
    assert decoded.as_dict() == expected


@pytest.mark.parametrize("meta", json.loads((FIXTURES / "malformed.json").read_text()))
def test_malformed_raises(meta: dict[str, object]) -> None:
    with pytest.raises(CodecError):
        CODEC.decode(meta)  # type: ignore[arg-type]


def test_absent_is_none() -> None:
    assert CODEC.decode({"other": 1}) is None


def test_encode_shape() -> None:
    lm = LabelMap.whole(Label(Integrity.TRUSTED_USER, Confidentiality.USER, Readers.of("b", "a")))
    meta = CODEC.encode(lm)
    assert meta[LABELS_KEY] == {"$": {"integrity": "trusted", "confidentiality": ["a", "b"]}}
    assert meta[CONF_KEY] == {"$": {"level": "user", "any": False, "integrity": "trusted_user"}}


def test_extension_keeps_trusted_user_apart_from_trusted_tool() -> None:
    for integrity in (Integrity.TRUSTED_USER, Integrity.TRUSTED_TOOL):
        label = Label(integrity, Confidentiality.PUBLIC, ANY)
        decoded = CODEC.decode(CODEC.encode(LabelMap.whole(label)))
        assert decoded is not None
        assert decoded.root == label


@pytest.mark.parametrize("claimed", ["trusted_user", "trusted_tool"])
def test_extension_never_raises_an_untrusted_entry(claimed: str) -> None:
    meta: JsonObject = {
        LABELS_KEY: {"$": {"integrity": "untrusted", "confidentiality": ["public"]}},
        CONF_KEY: {"$": {"level": "public", "any": True, "integrity": claimed}},
    }
    decoded = CODEC.decode(meta)
    assert decoded is not None
    assert decoded.root.integrity == Integrity.UNTRUSTED


def test_extension_can_lower_a_trusted_entry() -> None:
    meta: JsonObject = {
        LABELS_KEY: {"$": {"integrity": "trusted", "confidentiality": ["public"]}},
        CONF_KEY: {"$": {"level": "public", "any": True, "integrity": "untrusted"}},
    }
    decoded = CODEC.decode(meta)
    assert decoded is not None
    assert decoded.root.integrity == Integrity.UNTRUSTED


def test_extension_cannot_make_an_entry_with_no_reader_public_to_anyone() -> None:
    """``[]`` names no reader; an extension saying public and ANY contradicts it
    (the encoder writes that label as ``["public"]``), so the block decides."""
    meta: JsonObject = {
        LABELS_KEY: {"$": {"integrity": "untrusted", "confidentiality": []}},
        CONF_KEY: {"$": {"level": "public", "any": True}},
    }
    decoded = CODEC.decode(meta)
    assert decoded is not None
    assert decoded.root == Label(Integrity.UNTRUSTED, Confidentiality.SECRET, Readers(frozenset()))
    assert not decoded.root.readable_by("mallory")


@pytest.mark.parametrize("bad", ["root", 3, None, ["trusted_user"]])
def test_malformed_extension_integrity_is_ignored(bad: object) -> None:
    meta: JsonObject = {
        LABELS_KEY: {"$": {"integrity": "trusted", "confidentiality": ["public"]}},
        CONF_KEY: {"$": {"level": "public", "any": True, "integrity": bad}},  # type: ignore[dict-item]
    }
    decoded = CODEC.decode(meta)
    assert decoded is not None
    assert decoded.root.integrity == Integrity.TRUSTED_TOOL


_ALIASED_LABELS: list[tuple[str, JsonObject]] = [
    ("$['arguments']['body']", {"integrity": "untrusted", "confidentiality": []}),
    ("$.arguments.body", {"integrity": "trusted", "confidentiality": ["public"]}),
]
_ALIASED_EXTENSIONS: list[tuple[str, JsonObject]] = [
    ("$['arguments']['body']", {"level": "public", "any": True, "integrity": "trusted_user"}),
    ("$.arguments.body", {"level": "user", "any": False, "integrity": "trusted_tool"}),
]


@pytest.mark.parametrize("reverse", [False, True])
def test_aliased_keys_for_one_path_are_joined_in_either_order(reverse: bool) -> None:
    order = reversed if reverse else list
    meta: JsonObject = {LABELS_KEY: dict(order(_ALIASED_LABELS))}
    decoded = CODEC.decode(meta)
    assert decoded is not None
    body = decoded.as_dict()[("arguments", "body")]
    assert body == Label(Integrity.UNTRUSTED, Confidentiality.SECRET, Readers(frozenset()))


@pytest.mark.parametrize("reverse", [False, True])
def test_aliased_extension_keys_are_joined_in_either_order(reverse: bool) -> None:
    order = reversed if reverse else list
    trusted_public = {"integrity": "trusted", "confidentiality": ["public"]}
    meta: JsonObject = {
        LABELS_KEY: {"$['arguments']['body']": trusted_public},
        CONF_KEY: dict(order(_ALIASED_EXTENSIONS)),
    }
    decoded = CODEC.decode(meta)
    assert decoded is not None
    body = decoded.as_dict()[("arguments", "body")]
    assert body == Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, ANY)


def test_non_public_any_encodes_as_no_reader() -> None:
    meta = CODEC.encode(LabelMap.whole(Label(Integrity.UNTRUSTED, Confidentiality.SECRET, ANY)))
    assert meta[LABELS_KEY] == {"$": {"integrity": "untrusted", "confidentiality": []}}
    decoded = CODEC.decode(meta)
    assert decoded is not None
    assert decoded.root == Label(Integrity.UNTRUSTED, Confidentiality.SECRET, ANY)


def _represented(label: Label) -> tuple[Integrity, Confidentiality, Readers]:
    return (label.integrity, label.confidentiality, label.readers)


@given(label_maps())
def test_round_trip_lossless_on_represented_fields_and_never_upgrades(lm: LabelMap) -> None:
    decoded = CODEC.decode(CODEC.encode(lm))
    assert decoded is not None
    for path, label in lm:
        back = decoded.as_dict()[path]
        assert label.flows_to(back), "decode(encode(L)) must be at least as restrictive as L"
        assert _represented(back) == _represented(label)


@given(label_maps())
def test_round_trip_without_extension_never_upgrades(lm: LabelMap) -> None:
    """A consumer that ignores our extension key still never sees a weaker label."""
    meta = CODEC.encode(lm)
    del meta[CONF_KEY]
    decoded = CODEC.decode(meta)
    assert decoded is not None
    for path, label in lm:
        assert label.flows_to(decoded.as_dict()[path])


_AWKWARD_NAMES = st.frozensets(
    st.sampled_from(["public", "~public", "~", "~~a", "alice", "Public", ""]), max_size=4
)
_awkward_labels = st.builds(
    Label,
    st.sampled_from(list(Integrity)),
    st.sampled_from(list(Confidentiality)),
    st.one_of(st.just(ANY), _AWKWARD_NAMES.map(Readers)),
)


def test_principal_named_public_is_not_anyone() -> None:
    label = Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of("alice", "public"))
    meta = CODEC.encode(LabelMap.whole(label))
    assert meta[LABELS_KEY]["$"]["confidentiality"] == ["alice", "~public"]  # type: ignore[index, call-overload]
    decoded = CODEC.decode(meta)
    assert decoded is not None
    assert decoded.root == label
    del meta[CONF_KEY]
    bare = CODEC.decode(meta)
    assert bare is not None
    assert bare.root.readers == Readers.of("alice", "public")


def test_upstream_public_reader_still_means_anyone() -> None:
    meta = {LABELS_KEY: {"$": {"integrity": "untrusted", "confidentiality": ["a", "public"]}}}
    decoded = CODEC.decode(meta)  # type: ignore[arg-type]
    assert decoded is not None
    assert decoded.root.readers == ANY


@given(_awkward_labels)
def test_round_trip_holds_for_every_principal_name(label: Label) -> None:
    """I11 for reader names that collide with the ``public`` marker or the escape."""
    meta = CODEC.encode(LabelMap.whole(label))
    decoded = CODEC.decode(meta)
    assert decoded is not None
    assert label.flows_to(decoded.root)
    assert _represented(decoded.root) == _represented(label)
    del meta[CONF_KEY]
    bare = CODEC.decode(meta)
    assert bare is not None
    assert label.flows_to(bare.root)
