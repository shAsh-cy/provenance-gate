"""Agent Framework ``_meta["ifc"]`` codec: shapes, malformed input, I11, installed reader."""

import importlib

import pytest
from hypothesis import given
from provgate.codecs.agent_framework import IFC_KEY, PRINCIPALS_KEY, AgentFrameworkCodec
from provgate.codecs.base import CodecError
from provgate.labelmap import LabelMap
from provgate.labels import ANY, Confidentiality, Integrity, Label, Readers
from provgate.testing import label_maps, labels

CODEC = AgentFrameworkCodec()
NONE = Readers(frozenset())


def _encode(label: Label) -> dict[str, object]:
    block = CODEC.encode(LabelMap.whole(label))[IFC_KEY]
    assert isinstance(block, dict)
    return block


@pytest.mark.parametrize(
    ("label", "integrity", "confidentiality"),
    [
        (Label(Integrity.TRUSTED_USER, Confidentiality.PUBLIC), "trusted", "public"),
        (Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC), "trusted", "public"),
        (Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC), "untrusted", "public"),
        (Label(Integrity.UNTRUSTED, Confidentiality.USER), "untrusted", "private"),
        (Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET), "trusted", "private"),
        (Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC, NONE), "untrusted", "private"),
    ],
)
def test_encode_vocabulary(label: Label, integrity: str, confidentiality: str) -> None:
    assert _encode(label) == {"integrity": integrity, "confidentiality": confidentiality}


def test_reader_set_encodes_as_user_identity_with_principals() -> None:
    block = _encode(Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers.of("bob", "al")))
    assert block == {
        "integrity": "trusted",
        "confidentiality": "user_identity",
        "metadata": {
            PRINCIPALS_KEY: [
                {"tenant_id": "provgate", "user_id": "al"},
                {"tenant_id": "provgate", "user_id": "bob"},
            ]
        },
    }


def test_encode_uses_whole_label() -> None:
    lm = LabelMap.from_strings(
        {"$['content'][0]": Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)},
        Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC),
    )
    assert CODEC.encode(lm)[IFC_KEY] == {"integrity": "untrusted", "confidentiality": "public"}


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (
            {"integrity": "trusted", "confidentiality": "public"},
            Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC, ANY),
        ),
        (
            {"integrity": "untrusted", "confidentiality": "private"},
            Label(Integrity.UNTRUSTED, Confidentiality.SECRET, NONE),
        ),
        (
            {"integrity": "trusted", "confidentiality": "user_identity"},
            Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, NONE),
        ),
        (
            {
                "integrity": "trusted",
                "confidentiality": "user_identity",
                "metadata": {PRINCIPALS_KEY: [{"tenant_id": "t9", "user_id": "u"}]},
            },
            Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("t9/u")),
        ),
        (
            {"integrity": "trusted", "confidentiality": "user_identity", "metadata": {"x": 1}},
            Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, NONE),
        ),
    ],
)
def test_decode_most_restrictive_preimage(block: dict[str, object], expected: Label) -> None:
    decoded = CODEC.decode({IFC_KEY: block})  # type: ignore[dict-item]
    assert decoded is not None
    assert decoded.root == expected


@pytest.mark.parametrize(
    "block",
    [
        "trusted",
        {"integrity": "high", "confidentiality": "public"},
        {"integrity": "trusted"},
        {"integrity": "trusted", "confidentiality": "secret"},
        {"integrity": "trusted", "confidentiality": "user_identity", "metadata": []},
        {
            "integrity": "trusted",
            "confidentiality": "user_identity",
            "metadata": {PRINCIPALS_KEY: 3},
        },
        {
            "integrity": "trusted",
            "confidentiality": "user_identity",
            "metadata": {PRINCIPALS_KEY: [{"user_id": "u"}]},
        },
        {
            "integrity": "trusted",
            "confidentiality": "user_identity",
            "metadata": {PRINCIPALS_KEY: [{"tenant_id": "", "user_id": "u"}]},
        },
    ],
)
def test_malformed_raises(block: object) -> None:
    with pytest.raises(CodecError):
        CODEC.decode({IFC_KEY: block})  # type: ignore[dict-item]


def test_absent_is_none() -> None:
    assert CODEC.decode({"other": 1}) is None


@given(labels)
def test_i11_round_trip_never_upgrades(label: Label) -> None:
    decoded = CODEC.decode(CODEC.encode(LabelMap.whole(label)))
    assert decoded is not None
    back = decoded.root
    assert label.flows_to(back)
    # Fields this codec represents survive exactly.
    assert (back.integrity == Integrity.UNTRUSTED) == (label.integrity == Integrity.UNTRUSTED)
    if label.readers.principals:
        assert back.readers == label.readers
    if label.readers.is_any and label.confidentiality == Confidentiality.PUBLIC:
        assert back.confidentiality == Confidentiality.PUBLIC
        assert back.readers.is_any


@given(label_maps())
def test_i11_whole_map_round_trip(lm: LabelMap) -> None:
    decoded = CODEC.decode(CODEC.encode(lm))
    assert decoded is not None
    assert lm.whole_label().flows_to(decoded.root)


def test_installed_agent_framework_reads_our_block() -> None:
    try:
        security = importlib.import_module("agent_framework.security")
    except Exception as exc:
        pytest.skip(f"agent_framework.security does not import here: {type(exc).__name__}")
    meta = CODEC.encode(
        LabelMap.whole(Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of("alice")))
    )
    parsed = security._label_from_mcp_meta(meta)
    assert parsed is not None
    assert parsed.integrity == security.IntegrityLabel.UNTRUSTED
    assert parsed.confidentiality == security.ConfidentialityLabel.USER_IDENTITY
    full = security._parse_content_label(dict(meta[IFC_KEY]), source="test", allow_principals=True)
    assert full.metadata[security.PRINCIPAL_METADATA_KEY] == [
        {"tenant_id": "provgate", "user_id": "alice"}
    ]
    assert security.PRINCIPAL_METADATA_KEY == PRINCIPALS_KEY
